"""The ffmpeg video arguments for browser playback (app/watch.py): the ways to try and their filters."""

from app.engine.gpu import RENDER_NODE

SEGMENT = 4                 # seconds per segment


MODERN_VIDEO = {"h264", "avc1", "hevc", "h265"}


def attempts(the_plan, hw):
    """The ways to try, best first: [(way, tonemap)]. A copy needs no encoder at all. The GPU first: decoding on it
    and encoding on it, then decoding on the CPU and still encoding on it (a GPU cannot decode every old format: an
    Intel GPU has no MPEG-4 ASP at all), then the CPU for all of it."""
    if the_plan["video"] == "copy":
        return [("copy", False)]
    out = []
    for way in ([hw] if hw in ("vaapi", "nvenc") else []) + ["cpu"]:
        if the_plan["tonemap"]:
            out.append((way, True))
        out.append((way, False))
    if hw in ("vaapi", "nvenc"):
        upload = (hw + "_upload", False)
        # H.264 and HEVC are what GPUs decode. Anything else starts straight at the upload, without a failed try first.
        at = 0 if (the_plan.get("source_video") or "").lower() not in MODERN_VIDEO else next(n for n, entry in enumerate(out) if entry[0] == "cpu")
        out.insert(at, upload)
    return out


def video_args(the_plan, way, tonemap):
    """(input options, output options) for the picture."""
    if way == "copy":
        return [], ["-c:v", "copy"]
    height, rate = the_plan["height"], the_plan["bitrate"]
    gop = str(max(int(round(SEGMENT * float(the_plan.get("fps") or 24))), 1))
    rc = ["-b:v", "%dk" % rate, "-maxrate", "%dk" % rate, "-bufsize", "%dk" % (2 * rate), "-g", gop,
          "-force_key_frames", "expr:gte(t,n_forced*%d)" % SEGMENT]
    if way == "vaapi":
        chain = ("tonemap_vaapi=format=nv12:t=bt709:m=bt709:p=bt709," if tonemap else "") + \
            "scale_vaapi=w=-2:h=%d:format=nv12:mode=fast" % height
        return (["-hwaccel", "vaapi", "-hwaccel_device", RENDER_NODE, "-hwaccel_output_format", "vaapi"],
                ["-vf", chain, "-c:v", "h264_vaapi", "-bf", "0"] + rc)
    if way == "vaapi_upload":
        return (["-init_hw_device", "vaapi=va:%s" % RENDER_NODE, "-filter_hw_device", "va"],
                ["-vf", "format=nv12,hwupload,scale_vaapi=w=-2:h=%d:format=nv12:mode=fast" % height, "-c:v", "h264_vaapi", "-bf", "0"]
                + rc)
    if way == "nvenc_upload":
        return (["-init_hw_device", "cuda=cu", "-filter_hw_device", "cu"],
                ["-vf", "format=nv12,hwupload_cuda,scale_cuda=w=-2:h=%d:format=nv12" % height, "-c:v", "h264_nvenc",
                 "-preset", "p4", "-bf", "0"] + rc)
    if way == "nvenc":
        chain = "scale_cuda=w=-2:h=%d" % height + \
            (",tonemap_cuda=tonemap=bt2390:t=bt709:m=bt709:p=bt709:format=nv12" if tonemap else ":format=nv12")
        return (["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"],
                ["-vf", chain, "-c:v", "h264_nvenc", "-preset", "p4", "-bf", "0"] + rc)
    chain = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
             "zscale=t=bt709:m=bt709:r=tv," if tonemap else "") + "scale=-2:%d,format=yuv420p" % height
    return [], ["-vf", chain, "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high"] + rc
