# -*- coding: utf-8 -*-
import os, sys, subprocess, json
sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

# 工作目录：mp4 / wav / transcript 都放这里。
# 不传 ASR_WORK 就退回脚本所在目录（老行为）。
# 传了就各跑各的临时目录，多个转写可以并行，不会互相覆盖 dy.mp4。
WORK = os.environ.get("ASR_WORK") or HERE
os.makedirs(WORK, exist_ok=True)

wav = os.path.join(WORK, "audio.wav")
mp4 = os.path.join(WORK, "dy.mp4")
if not os.path.exists(mp4):
    sys.exit(f"缺少视频文件：{mp4}")
# 只在 wav 缺失或比 mp4 旧的时候重转。
# 原来只判 exists，换了视频不换 wav，转写出来的是上一条的内容（2026-11-14 踩过）。
stale = (not os.path.exists(wav)) or os.path.getmtime(wav) < os.path.getmtime(mp4)
if stale:
    if os.path.exists(wav):
        os.remove(wav)
    subprocess.run(["ffmpeg", "-y", "-i", mp4, "-vn",
                    "-ac", "1", "-ar", "16000", "-f", "wav", wav],
                   check=True, capture_output=True)
print("wav ok", os.path.getsize(wav), "work", WORK)

from faster_whisper import WhisperModel
size = sys.argv[1] if len(sys.argv) > 1 else "small"

# 线程数：实测这台机器（Ryzen AI MAX+ 395，16C/32T）上 ctranslate2 开满 32 线程最慢。
# 同一条 314 秒视频，tiny 模型：32 线程 65.5s，8 线程 29.9s，4 线程 26.0s。
# 并发场景更明显：9 条各 3 线程 72.5 秒全跑完（7.45 条/分），
# 而各开 32 线程会让 288 个线程抢 32 个核，反而退化。
# 默认 4，可用 ASR_THREADS 覆盖。
try:
    threads = int(os.environ.get("ASR_THREADS", "4"))
except ValueError:
    threads = 4
threads = max(1, min(32, threads))

# 模型永远从脚本目录下的 models/ 找，多进程共享一份，不重复下载。
model = WhisperModel(size, device="cpu", compute_type="int8", cpu_threads=threads,
                     download_root=os.path.join(HERE, "models"))
# 提示词：告诉 whisper 这段话大概是什么领域的，能显著改善专名识别。
# 原来这里硬编码了「GitHub、Sherlock、开源、本地部署」——那是 7703777519136148774 那期的词，
# 换一条视频它一个都不出现，反而把别的词带偏（2026-11-14 实测）。
# 现在按优先级取：环境变量 ASR_PROMPT > 第二个参数 > 通用兜底。
DEFAULT_PROMPT = "以下是简体中文口播视频的转写。"
prompt = os.environ.get("ASR_PROMPT") or (sys.argv[2] if len(sys.argv) > 2 else "") or DEFAULT_PROMPT
print("prompt", prompt[:80])
segs, info = model.transcribe(wav, language="zh", beam_size=5, vad_filter=True,
                              initial_prompt=prompt)
lines = []
for s in segs:
    line = f"[{s.start:5.2f}-{s.end:5.2f}] {s.text.strip()}"
    print(line)
    lines.append(line)
out = os.path.join(WORK, f"transcript_{size}.txt")
open(out, "w", encoding="utf-8").write("\n".join(lines))
print("DONE", size, "threads", threads, info.duration, "->", out)
