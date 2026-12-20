"""Decode a local movie into bounded, metadata-free features. FFmpeg on PATH."""
import array
import hashlib
import json
import math
from pathlib import Path
import shutil
import statistics
import subprocess
import sys

def digest(data):
    return hashlib.sha256(data).hexdigest()

def source_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def run(binary, *args):
    exe = shutil.which(binary)
    if not exe:
        raise ValueError(
            f"未找到 {binary}。请先安装 FFmpeg 并加入系统 PATH（Windows 可在终端运行 winget install Gyan.FFmpeg 后重开终端）。"
        )
    try:
        return subprocess.run([exe, "-v", "error", *args], capture_output=True,
                              check=True, timeout=45).stdout
    except (OSError, subprocess.SubprocessError):
        raise ValueError("本地解码失败。检查 FFmpeg / ffprobe、媒体格式和读取权限。") from None

def inspect_opening(file):
    path = Path(file).resolve(strict=True)
    if not path.is_file() or path.suffix.lower() not in {".mp4",".mov",".mkv",".webm"}:
        raise ValueError("仅接受本地 MP4、MOV、MKV、WebM 文件")
    sha = source_hash(path)
    opts = ("-protocol_whitelist","file","-format_whitelist","mov,matroska,webm")
    def probe(*args):
        return json.loads(run("ffprobe",*opts,*args,"-of","json",str(path)))
    info = probe("-show_entries","format=start_time:stream=index,codec_type:stream_disposition=attached_pic")
    streams = info.get("streams", [])
    real_videos = [
        s for s in streams
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    origin = float(info["format"].get("start_time",0))
    if not math.isfinite(origin) or abs(origin) > .001 or len(real_videos) != 1 or len(audios) > 1:
        raise ValueError("目前要求时间轴从 0 开始、单画面、至多一条音轨（已自动忽略内嵌封面图；如仍报错请用剪映/FFmpeg 重新导出标准 MP4）")
    v_idx = real_videos[0]["index"]
    frames = probe("-select_streams",str(v_idx),"-read_intervals","%+2.2",
                   "-show_entries","frame=best_effort_timestamp_time,duration_time")["frames"]
    edge = 0.0
    for f in frames:
        t = float(f["best_effort_timestamp_time"])
        if t >= 2:
            break
        d = float(f.get("duration_time",0))
        if not math.isfinite(t+d) or d<=0 or t < 0 or abs(t-edge)>.005:
            raise ValueError("画面时间线不连续或帧时长不可核")
        edge = t+d
    if edge < 1.9995:
        raise ValueError("画面未覆盖完整两秒")
    def raw(*args):
        return run("ffmpeg","-nostdin",*opts,"-i",str(path),*args,"-")
    # Downsample only AFTER the trim. Keep burned-in pixels, ignore subtitles, cover art and tags.
    pixels = raw("-map",f"0:{v_idx}","-vf","trim=start=0:end=2,fps=8,scale=64:36:flags=area,format=gray",
                 "-frames:v","16","-f","rawvideo")
    size=64*36
    if len(pixels)!=size*16:
        raise ValueError("取样帧不足")
    pcm=b""
    if audios:
        a_idx = audios[0]["index"]
        pcm=raw("-map",f"0:{a_idx}","-af","atrim=start=0:end=2,aresample=16000:first_pts=0,atrim=end_sample=32000",
                "-ac","1","-f","s16le")
    pcm = pcm[:64000].ljust(64000,b"\0")
    if source_hash(path)!=sha:
        raise ValueError("取样期间母片变化")
    a=array.array("h",pcm)
    if sys.byteorder!="little":
        a.byteswap()
    rms=math.sqrt(statistics.mean(x*x for x in a))
    change=statistics.mean(abs(x-y) for x,y in zip(pixels,pixels[size:]))
    texture=statistics.mean(abs(x-y) for i,(x,y) in enumerate(zip(pixels,pixels[1:])) if i%64!=63)
    contrast=statistics.pstdev(pixels[:size])
    # Four inspection windows. Assign each transition to the later sample.
    # Neither the local regression nor the optional remote request uses these rows.
    timeline=[]
    for i in range(4):
        start=max(1,4*i)*size
        end=(4*i+4)*size
        delta=statistics.fmean(abs(x-y) for x,y in zip(pixels[start:end],pixels[start-size:end-size]))
        level=math.sqrt(statistics.fmean(x*x for x in a[8000*i:8000*(i+1)]))
        timeline.append(dict(start_s=i/2, frame_delta=round(delta,2),
                             rms_dbfs=round(20*math.log10(level/32768),1) if level else None))
    return {"source":sha,"opening":digest(pixels+pcm),"timeline":timeline,
            "x":[round(x,6) for x in (change,texture,contrast,math.log1p(rms))]}
