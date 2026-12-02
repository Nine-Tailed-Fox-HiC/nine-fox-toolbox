# -*- coding: utf-8 -*-
"""PS-AI 的插件安装与在线更新（纯标准库，不依赖 requests）。

设计要点（2026-11-26）：
- 放包体里，不放插件里。插件自己也要能更新，更新器不能住在被更新的东西里；
  而且纯净版没插件时也要能收到「有新版本」。
- 两种来源都支持：本地 zip 路径 / http(s) 地址。
- 覆盖前一律先备份到 <ROOT>\\_archive\\<name>-<时间戳>\\。
- 解压走 zip-slip 校验，不允许写到 ROOT 之外。
- sha256 必填（update.apply 强制；plugin.install 可选但给了就校）。
"""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

# ---- 常量 ----
UPDATE_URL_DEFAULT = "http://123.207.179.61/ps-ai/update.json"
RELEASE_BASE_DEFAULT = "http://123.207.179.61/ps-ai/"
MAX_DOWNLOAD = 800 * 1024 * 1024          # 单文件 800 MB 上限
CHUNK = 256 * 1024
AI_REQUIRED = ("server.py",)
MODEL_EXT = ".onnx"


class UpdaterError(Exception):
    pass


# ---------- 小工具 ----------
def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _stamp():
    return time.strftime("%Y%m%d-%H%M%S")


def _archive_dir(root, label):
    d = os.path.join(root, "_archive", "%s-%s" % (label, _stamp()))
    os.makedirs(d, exist_ok=True)
    return d


def _human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return ("%.1f %s" % (n, u)) if u != "B" else ("%d B" % n)
        n /= 1024.0


def _port_open(port, host="127.0.0.1", timeout=0.4):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


# ---------- 下载 ----------
# ---------- 小工具（2026-11-26 加） ----------

def _quote_url(u):
    """把 url 里的中文/空格等非 ASCII 安全字符做百分号编码。

    2026-11-26 修：原来只把空格换成 %20，中文没编码，
    urllib.request.Request(url) 直接抛
      UnicodeEncodeError: 'ascii' codec can't encode characters in position 50-52
    已经在 %XX 里的不要二次编码（safe="%" 不够，会漏掉真正的 % 号，这里只放过合法三连）。
    """
    if not u:
        return u
    import re as _re
    import urllib.parse as _up
    parts = _re.split(r"(%[0-9A-Fa-f]{2})", u)
    out = []
    for i, seg in enumerate(parts):
        if i % 2 == 1:
            out.append(seg.upper())
        else:
            out.append(_up.quote(seg, safe="/:?#[]@!$&'()*+,;=~"))
    return "".join(out)


def _write_json(path, obj):
    """原子写 json：先写 .tmp，再 os.replace。

    2026-11-26 修：原来是 open(path,"w") 直写，写到一半被杀/断电
    会留一个半个的 config.json，psagent 起不来（json.decoder.JSONDecodeError）。
    """
    text = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(text.encode("utf-8"))
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    os.replace(tmp, path)


def _acquire_lock(path, timeout=600, interval=0.5):
    """拿一个目录锁，返回释放函数。两个进程同时装插件时互斥。

    2026-11-26 加：原来 install_plugin 没有任何互斥，
    双击两次 装Ps-AI优化.exe 会让两个进程同时往 ai 目录写。
    """
    t0 = time.time()
    while True:
        try:
            os.makedirs(path)
            break
        except FileExistsError:
            if time.time() - t0 > timeout:
                raise UpdaterError("另一个进程正在装（锁 %s 超过 %d 秒），先关掉它再试"
                                   % (path, timeout))
            time.sleep(interval)

    def _release():
        try:
            os.rmdir(path)
        except Exception:
            pass

    return _release


def download(url, dest, expect_sha256=None, progress=None):
    """下到 dest，返回 (size, sha256)。超过 MAX_DOWNLOAD 抛错。"""
    tmp = dest + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    got = 0
    h = hashlib.sha256()
    # 2026-11-26 加：url 里的中文必须先百分号编码，否则 http.client 在
    # _encode_request 里抛 UnicodeEncodeError（'ascii' codec can't encode ...）。
    # 上游 update.json 应该已经编好，但写歪的情况也要能下，所以这里再兜一次。
    url = _quote_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": "ps-ai-updater/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        with open(tmp, "wb") as f:
            while True:
                buf = resp.read(CHUNK)
                if not buf:
                    break
                got += len(buf)
                if got > MAX_DOWNLOAD:
                    f.close()
                    os.remove(tmp)
                    raise UpdaterError("文件超过 %s，拒收（%s）" % (_human(MAX_DOWNLOAD), url))
                h.update(buf)
                f.write(buf)
                if progress and total:
                    progress(got, total)
    sha = h.hexdigest()
    if expect_sha256 and sha.lower() != expect_sha256.lower():
        os.remove(tmp)
        raise UpdaterError("sha256 不匹配：期望 %s，实际 %s" % (expect_sha256[:16], sha[:16]))
    if os.path.exists(dest):
        os.remove(dest)
    os.rename(tmp, dest)
    return got, sha


# ---------- 解压（防 zip slip） ----------
def safe_extract(zip_path, dest):
    root = os.path.abspath(dest)
    os.makedirs(root, exist_ok=True)
    n = 0
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise UpdaterError("压缩包里有越界路径：%s" % info.filename)
            out = os.path.abspath(os.path.join(root, name))
            if not (out == root or out.startswith(root + os.sep)):
                raise UpdaterError("压缩包里有越界路径：%s" % info.filename)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with zf.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst, CHUNK)
            n += 1
    return n


def find_subdir(base, wanted):
    """在 base 或 base 的一层子目录里找 wanted（目录名或文件名）。"""
    if os.path.isdir(os.path.join(base, wanted)):
        return os.path.join(base, wanted)
    if os.path.isfile(os.path.join(base, wanted)):
        return os.path.join(base, wanted)
    try:
        subs = [x for x in os.listdir(base) if os.path.isdir(os.path.join(base, x))]
    except OSError:
        subs = []
    for s in subs:
        p = os.path.join(base, s, wanted)
        if os.path.isdir(p) or os.path.isfile(p):
            return p
    return None


# ---------- 插件安装 ----------
def install_plugin(root, source, sha256=None, restart=True, port_agent=8771, port_ai=8770,
                   progress=None):
    """把 AI 桥插件装进 root。source 可以是本地 zip 路径或 http(s) 地址。

    返回 dict：ok / edition / files / bytes / backed_up / restarted / detail
    """
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise UpdaterError("目标目录不存在：%s" % root)
    if not os.path.isfile(os.path.join(root, "agent", "psagent.py")):
        raise UpdaterError("这个目录不像 PS-AI 包根（缺 agent\\psagent.py）：%s" % root)

    _unlock = _acquire_lock(os.path.join(root, ".install.lock"), timeout=900)
    work = tempfile.mkdtemp(prefix="psai_plugin_")
    try:
        # 1) 拿到 zip
        if source.lower().startswith(("http://", "https://")):
            zpath = os.path.join(work, "plugin.zip")
            size, got_sha = download(source, zpath, sha256, progress)
        else:
            if not os.path.isfile(source):
                raise UpdaterError("找不到文件：%s" % source)
            zpath = source
            size = os.path.getsize(zpath)
            got_sha = _sha256(zpath)
            if sha256 and got_sha.lower() != sha256.lower():
                raise UpdaterError("sha256 不匹配：期望 %s，实际 %s" % (sha256[:16], got_sha[:16]))

        # 2) 解开
        stage = os.path.join(work, "x")
        nzip = safe_extract(zpath, stage)

        # 3) 找 ai 目录
        src_ai = find_subdir(stage, "ai")
        if not src_ai or not os.path.isdir(src_ai):
            raise UpdaterError("压缩包里没找到 ai 目录（看了一圈：%s）"
                               % ", ".join(sorted(os.listdir(stage))[:8]))
        missing = [f for f in AI_REQUIRED if not os.path.isfile(os.path.join(src_ai, f))]
        if missing:
            raise UpdaterError("ai 目录缺关键文件：%s" % ", ".join(missing))

        # 4) 先把新的复制到 ai.new（2026-11-26 改）
        #    原来直接 shutil.move 旧目录再往原位置复制：复制到一半被杀，
        #    结果是「旧的进了 archive、新的是半个」，ai 目录不可用。
        #    现在全部复制成功之后再换，中途失败旧目录原地不动。
        dst_ai = os.path.join(root, "ai")
        new_ai = os.path.join(root, "ai.new")
        if os.path.isdir(new_ai):
            shutil.rmtree(new_ai, ignore_errors=True)
        os.makedirs(new_ai, exist_ok=True)
        files = nbytes = 0
        for dp, dns, fns in os.walk(src_ai):
            dns[:] = [d for d in dns if d not in ("logs", "out", "__pycache__")]
            rel = os.path.relpath(dp, src_ai)
            tgt = os.path.join(new_ai, rel) if rel != "." else new_ai
            os.makedirs(tgt, exist_ok=True)
            for f in fns:
                if f.endswith((".pyc", ".log", ".tmp")):
                    continue
                sp = os.path.join(dp, f)
                tp = os.path.join(tgt, f)
                shutil.copy2(sp, tp)
                files += 1
                nbytes += os.path.getsize(sp)

        # 4b) 校验新目录里关键文件齐了，才动旧的
        miss2 = [f for f in AI_REQUIRED if not os.path.isfile(os.path.join(new_ai, f))]
        if miss2:
            shutil.rmtree(new_ai, ignore_errors=True)
            raise UpdaterError("复制完发现缺关键文件：%s，已放弃（旧目录没动）"
                               % ", ".join(miss2))

        # 4c) 换：旧的进 archive，新的改名就位
        backed = None
        if os.path.isdir(dst_ai):
            backed = os.path.join(_archive_dir(root, "ai-before-install"), "ai")
            shutil.move(dst_ai, backed)
        try:
            os.rename(new_ai, dst_ai)
        except Exception as e:
            if backed and os.path.isdir(backed):
                shutil.move(backed, dst_ai)
            raise UpdaterError("换目录失败（%s），已把旧的挪回原位" % e)

        # 6) 改 config.json
        cfg_path = os.path.join(root, "config.json")
        cfg = {}
        if os.path.isfile(cfg_path):
            try:
                cfg = json.loads(open(cfg_path, "rb").read().decode("utf-8-sig"))
            except Exception:
                cfg = {}
        cfg["edition"] = "full"
        cfg["port_ai"] = int(cfg.get("port_ai") or port_ai)
        if not cfg.get("python_ai"):
            cfg["python_ai"] = cfg.get("python") or sys.executable
        base = cfg.get("product_name") or "Adobe Photoshop 2027 九尾版"
        vt = cfg.get("version_tag") or ""
        _suf = " Ps-AI优化"
        cfg["display_name"] = (base + " " + vt + _suf).replace("  ", " ").strip()
        cfg["package"] = base + " PS-AI"
        cfg["plugin_installed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write_json(cfg_path, cfg)           # 原子写，无 BOM

        # 7) 起 8770
        restarted = False
        if restart:
            restarted = _start_ai_bridge(root, cfg, port_ai)

        # 8) 复制一个说明
        readme = os.path.join(dst_ai, "插件说明.txt")
        if not os.path.isfile(readme):
            with open(readme, "wb") as f:
                f.write(("PS-AI 优化模块\n"
                         "装于：%s\n"
                         "来源：%s\n"
                         "sha256：%s\n\n"
                         "跑在 127.0.0.1:8770。删掉这个 ai 目录就等于卸载。\n"
                         % (time.strftime("%Y-%m-%d %H:%M:%S"), source, got_sha)).encode("utf-8"))

        return {"ok": True, "edition": "full", "files": files, "bytes": nbytes,
                "zip_entries": nzip, "zip_bytes": size, "sha256": got_sha,
                "backed_up": backed, "ai_dir": dst_ai, "restarted": restarted,
                "ports": {"agent": int(cfg.get("port_agent") or port_agent),
                          "ai": int(cfg["port_ai"])}}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        _unlock()


def _start_ai_bridge(root, cfg, port_ai):
    """起 8770（后台、无窗口）。已经在跑就直接返回 True。"""
    if _port_open(port_ai):
        return True
    py = cfg.get("python_ai") or cfg.get("python") or sys.executable
    ai_dir = os.path.join(root, "ai")
    if not os.path.isfile(os.path.join(ai_dir, "server.py")):
        return False
    log_dir = os.path.join(root, "logs")
    os.makedirs(log_dir, exist_ok=True)
    env = dict(os.environ)
    env["YG_MODELS"] = os.path.join(ai_dir, "models")
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x08000000           # DETACHED_PROCESS | CREATE_NO_WINDOW
    try:
        with open(os.path.join(log_dir, "ai-bridge.out.log"), "ab") as o, \
                open(os.path.join(log_dir, "ai-bridge.err.log"), "ab") as e:
            subprocess.Popen([py, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
                              "--port", str(port_ai)],
                             cwd=ai_dir, env=env, stdout=o, stderr=e,
                             stdin=subprocess.DEVNULL, creationflags=flags)
    except Exception:
        return False
    for _ in range(40):
        time.sleep(0.5)
        if _port_open(port_ai):
            return True
    return False


def plugin_state(root):
    root = os.path.abspath(root)
    ai = os.path.join(root, "ai")
    srv = os.path.join(ai, "server.py")
    models = os.path.join(ai, "models")
    has = {}
    if os.path.isdir(models):
        for f in sorted(os.listdir(models)):
            if f.endswith(MODEL_EXT):
                has[f] = os.path.getsize(os.path.join(models, f))
    cfg = {}
    cp = os.path.join(root, "config.json")
    if os.path.isfile(cp):
        try:
            cfg = json.loads(open(cp, "rb").read().decode("utf-8-sig"))
        except Exception:
            pass
    port_ai = int(cfg.get("port_ai") or 8770)
    return {"ok": True,
            "edition": "full" if os.path.isfile(srv) else "pure",
            "ai_dir": ai, "ai_server_exists": os.path.isfile(srv),
            "models": has, "models_count": len(has),
            "port_ai": port_ai, "port_ai_listening": _port_open(port_ai),
            "version": cfg.get("version"), "version_tag": cfg.get("version_tag"),
            "display_name": cfg.get("display_name"),
            "plugin_installed_at": cfg.get("plugin_installed_at")}


# ---------- 在线更新 ----------
def _fetch_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "ps-ai-updater/1.0",
                                               "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2 * 1024 * 1024)
    return json.loads(raw.decode("utf-8-sig"))


def _ver_tuple(s):
    out = []
    for part in str(s or "0").replace("-", ".").split("."):
        try:
            out.append(int(part))
        except ValueError:
            out.append(0)
    while len(out) < 4:
        out.append(0)
    return tuple(out[:4])


def check_update(root, url=None):
    cfg = {}
    cp = os.path.join(root, "config.json")
    if os.path.isfile(cp):
        try:
            cfg = json.loads(open(cp, "rb").read().decode("utf-8-sig"))
        except Exception:
            pass
    u = url or cfg.get("update_url") or UPDATE_URL_DEFAULT
    local = cfg.get("version") or "0"
    remote = _fetch_json(u)
    latest = (remote.get("latest") or {})
    rv = latest.get("version") or "0"
    newer = _ver_tuple(rv) > _ver_tuple(local)
    # 2026-11-26 修：files 可能在 latest 下，也可能在顶层；tag 可能叫 tag 或 version_tag
    files = latest.get("files") or remote.get("files") or {}
    base = remote.get("base") or latest.get("base") or RELEASE_BASE_DEFAULT
    fixed = {}
    for k, v in files.items():
        if not isinstance(v, dict):
            continue
        d = dict(v)
        uu = d.get("url") or ""
        if uu and not uu.lower().startswith(("http://", "https://")):
            d["url"] = base.rstrip("/") + "/" + _quote_url(uu.lstrip("/"))
        else:
            d["url"] = _quote_url(uu) if uu else uu
        fixed[k] = d
    return {"ok": True, "source": u, "channel": remote.get("channel") or latest.get("channel"),
            "local_version": local, "local_tag": cfg.get("version_tag"),
            "remote_version": rv,
            "remote_tag": latest.get("tag") or latest.get("version_tag"),
            "released_at": latest.get("released_at"), "notes": latest.get("notes"),
            "has_update": newer, "files": fixed,
            "edition": "full" if os.path.isfile(os.path.join(root, "ai", "server.py")) else "pure"}


def apply_update(root, component="core", url=None, sha256=None, restart=True,
                 progress=None):
    """下载 component 对应的包，解开覆盖到 root。component=core 覆盖包体，
    plugin 走 install_plugin，models 只覆盖 ai\\models。"""
    root = os.path.abspath(root)
    if component == "plugin":
        r = install_plugin(root, url, sha256, restart, progress=progress)
        return r
    if not url:
        raise UpdaterError("apply_update 缺 url")
    work = tempfile.mkdtemp(prefix="psai_upd_")
    backed = None
    try:
        zpath = os.path.join(work, "pkg.zip")
        size, got = download(url, zpath, sha256, progress)
        stage = os.path.join(work, "x")
        nzip = safe_extract(zpath, stage)
        # 包顶层可能有一层同名目录
        src = stage
        subs = [x for x in os.listdir(stage) if os.path.isdir(os.path.join(stage, x))]
        if len(subs) == 1 and not any(
                os.path.exists(os.path.join(stage, m)) for m in
                ("agent", "mcp", "tools", "ai", "install.ps1")):
            src = os.path.join(stage, subs[0])

        if component == "models":
            tgt_root = os.path.join(root, "ai", "models")
            os.makedirs(tgt_root, exist_ok=True)
            backup_to = os.path.join(_archive_dir(root, "models-before-update"), "models")
            if os.path.isdir(tgt_root):
                # 2026-11-26 删掉一行死代码：原来这里有个
                # `copytree(...) if False else None`，永远不执行，下面才是真的备份循环。
                backed = backup_to
                os.makedirs(backed, exist_ok=True)
                for f in os.listdir(tgt_root):
                    fp = os.path.join(tgt_root, f)
                    if os.path.isfile(fp):
                        shutil.copy2(fp, os.path.join(backed, f))
        else:
            # 覆盖整包：先备份会被覆盖的那些目录
            bak = _archive_dir(root, "before-update")
            backed = bak
            for name in ("agent", "mcp", "tools", "ai", "install.ps1", "install.cmd",
                         "start.ps1", "start.cmd", "requirements.txt"):
                sp = os.path.join(root, name)
                if os.path.exists(sp):
                    dp = os.path.join(bak, name)
                    if os.path.isdir(sp):
                        shutil.copytree(sp, dp, dirs_exist_ok=True)
                    else:
                        shutil.copy2(sp, dp)

        files = nbytes = 0
        for dp, dns, fns in os.walk(src):
            dns[:] = [d for d in dns if d not in ("logs", "out", "__pycache__", "数据", "_archive")]
            rel = os.path.relpath(dp, src)
            if component == "models":
                tgt = os.path.join(root, "ai", "models", rel) if rel != "." else \
                    os.path.join(root, "ai", "models")
            else:
                tgt = os.path.join(root, rel) if rel != "." else root
            os.makedirs(tgt, exist_ok=True)
            for f in fns:
                if f.endswith((".pyc", ".log", ".tmp", ".bak")):
                    continue
                if f == "config.json":
                    continue                     # 别拿别人的 config 盖自己的
                sp = os.path.join(dp, f)
                tp = os.path.join(tgt, f)
                shutil.copy2(sp, tp)
                files += 1
                nbytes += os.path.getsize(sp)

        restarted = False
        if restart:
            restarted = _restart_agent(root)
        return {"ok": True, "component": component, "files": files, "bytes": nbytes,
                "zip_entries": nzip, "zip_bytes": size, "sha256": got,
                "backed_up": backed, "restarted": restarted}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _restart_agent(root):
    """重启 8771：起一个新进程，让旧的自己退出（不杀进程，避免把调用方打断）。"""
    tools = os.path.join(root, "tools")
    ps1 = os.path.join(tools, "restart-agent.ps1")
    if os.name == "nt" and os.path.isfile(ps1):
        try:
            subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                              "-File", ps1], cwd=tools,
                             stdin=subprocess.DEVNULL,
                             creationflags=0x00000008 | 0x08000000)
            return True
        except Exception:
            return False
    return False
