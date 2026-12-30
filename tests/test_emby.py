import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[1] / "stack/services/emby"


@pytest.mark.parametrize(
    ("args", "allowed"),
    [
        ("-version", True),
        ("-c:v:0 h264 -i movie.mkv -c:v:0 copy -c:a:0 copy stream.ts", True),
        ("-c:v:0 h264 -i movie.mkv -c:v:0 libx264 -c:a copy stream.ts", False),
        ("-i movie.mkv -c:v:0 libx264 -c:v:1 copy -c:a copy stream.ts", False),
        ("-i movie.mkv -frames:v 1 cover.jpg", True),
        ("-i movie.mkv -f image2pipe pipe:1", True),
        ("-i movie.mkv -c:v:0 copy -c:a:0 copy stream.ts", True),
        ("-i movie.mkv -c copy -c:v libx264 stream.ts", False),
        ("-i movie.mkv -c:v copy -c:a aac stream.ts", False),
        ("-i movie.mkv -c:v libx265 -c:a copy stream.ts", False),
        ("-i movie.mkv stream.mp4", False),
    ],
)
def test_playback(args, allowed):
    wrapper = (SCRIPTS / "ffmpeg").read_text().replace("/bin/ffmpeg.real", "/bin/true")
    result = subprocess.run(
        ["sh", "-c", wrapper, "ffmpeg", *args.split()], check=False, capture_output=True
    )
    assert (result.returncode == 0) == allowed


def test_policy(tmp_path):
    folder = tmp_path / "config/users/user"
    folder.mkdir(parents=True)
    policy = folder / "policy.xml"
    policy.write_text(
        "<EnableVideoPlaybackTranscoding>true</EnableVideoPlaybackTranscoding>\n<EnablePlaybackRemuxing>true</EnablePlaybackRemuxing>"
    )
    wrapper = (
        (SCRIPTS / "start")
        .read_text()
        .replace("/config/config", str(tmp_path / "config"))
        .replace("exec /init", "exec true")
        .replace('chown "', 'true "')
    )
    subprocess.run(["sh", "-ec", wrapper], check=True)
    assert "Transcoding>false" in policy.read_text()
    assert "Remuxing>true" in policy.read_text()


@pytest.mark.parametrize("video,allowed", [("copy", True), ("libx264", False)])
def test_optional_audio(video, allowed, monkeypatch):
    monkeypatch.setenv("SERVARR_AUDIO_TRANSCODING", "true")
    wrapper = (SCRIPTS / "ffmpeg").read_text().replace("/bin/ffmpeg.real", "/bin/true")
    args = f"-c:v:0 h264 -i test.mkv -c:v:0 {video} -c:a:0 libmp3lame test.ts -vn -an -c:s:0 webvtt subtitles.vtt"
    result = subprocess.run(["sh", "-c", wrapper, "ffmpeg", *args.split()], check=False)
    assert (result.returncode == 0) == allowed
