# -*- coding: utf-8 -*-
"""mock_panel.py — 模拟 CEP 面板，用来在"面板没打开"时自测 agent 的 ps.exec 管道。

它不做任何 Photoshop 操作：拉到 job 后直接回一个固定串。
用途：验证 8771 的队列 / 超时 / 结果解析 / _wrap_for_panel 都不会崩。
真面板点开以后，同样的协议由 CEP 里的 CSInterface.evalScript 执行真 jsx。

用法：
    python mock_panel.py            # 一直跑，Ctrl+C 退出
    python mock_panel.py --once     # 只处理一个 job 就退出
    python mock_panel.py --reply "MOCK_OK"
"""
import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8771"
SEQ = 0


def _post(path, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE + path, data=body,
        headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def _get(path):
    with urllib.request.urlopen(BASE + path, timeout=30) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def main():
    global SEQ
    reply_text = "MOCK_OK"
    once = False
    args = sys.argv[1:]
    if "--once" in args:
        once = True
    if "--reply" in args:
        reply_text = args[args.index("--reply") + 1]

    print("[mock] 连接 %s，回复内容=%r once=%s" % (BASE, reply_text, once))
    served = 0
    while True:
        SEQ += 1
        try:
            _post("/panel/hello", {"seq": SEQ, "kind": "mock"})
            job = _get("/panel/pull?t=%d" % SEQ)
        except Exception as e:  # noqa: BLE001
            print("[mock] 连不上 agent: %s" % e)
            time.sleep(1.5)
            continue

        if job and job.get("id"):
            jid = job["id"]
            jsx = (job.get("jsx") or "")[:60].replace("\n", " ")
            print("[mock] 拿到 job id=%s jsx=%r" % (jid, jsx))
            try:
                _post("/panel/reply", {"id": jid, "result": reply_text, "error": ""})
                print("[mock] 已回 %r" % reply_text)
            except Exception as e:  # noqa: BLE001
                print("[mock] 回执失败: %s" % e)
            served += 1
            if once:
                print("[mock] --once 完成，退出")
                return 0
        time.sleep(0.25)


if __name__ == "__main__":
    sys.exit(main() or 0)
