"""TC-01-10 用真实媒体工具检验普通和分片 MP4 的末包截断与载荷损坏。

本机有 FFmpeg 和 ffprobe 时随 pytest 运行。在仓库根目录用 PowerShell 也可单独运行
    docker build -t cvi-mp4-test backend
    Get-Content -Encoding UTF8 backend/tests/test_mp4_packets.py | docker run --rm -i --network none cvi-mp4-test python -
"""

from io import BytesIO
import json
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.video_upload import VideoUploadError, save_video_upload


def flip_payload_bit(source, stream, offset, mask):
    # 根据实际包位置修改载荷，保持文件长度、样本表和包边界不变。
    report = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-select_streams", stream,
            "-show_entries", "packet=pos,size", "-of", "json", str(source),
        ],
        timeout=10,
    )
    packets = json.loads(report)["packets"]
    packet = packets[len(packets) // 2]
    assert offset < int(packet["size"])
    damaged = bytearray(source.read_bytes())
    damaged[int(packet["pos"]) + offset] ^= mask
    return bytes(damaged)


@unittest.skipUnless(which("ffmpeg") and which("ffprobe"), "需要 FFmpeg 和 ffprobe，亦可在后端镜像运行")
class TestMediaPackets(unittest.TestCase):
    def test_standard_mp4(self):
        # moov 前置，文件以媒体数据结束。
        self.check_media("+faststart")

    def test_fragmented_mp4(self):
        # 省略可选的尾部索引，确保截去的是媒体包中的字节。
        self.check_media("+frag_keyframe+empty_moov+default_base_moof+skip_trailer")

    def check_media(self, movflags):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "sample.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10",
                    "-f", "lavfi", "-i", "sine=frequency=450:sample_rate=48000",
                    "-t", "1", "-c:v", "libx264", "-threads", "1", "-g", "5",
                    "-c:a", "aac", "-movflags", movflags, str(source),
                ],
                check=True, timeout=30,
            )
            data = source.read_bytes()
            course_id = uuid4()
            storage = Path(tmp) / "media"
            settings = {"VIDEO_STORAGE_DIR": str(storage)}
            with patch("app.video_upload.load_settings", return_value=settings):
                saved = save_video_upload(course_id, "complete.mp4", BytesIO(data))
                for name, corrupt in (
                    ("short.mp4", data[:-1]),
                    ("aac.mp4", flip_payload_bit(source, "a:0", 0, 0x80)),
                    ("h264.mp4", flip_payload_bit(source, "v:0", 15, 0x08)),
                ):
                    with self.subTest(name=name):
                        with self.assertRaises(VideoUploadError) as failure:
                            save_video_upload(course_id, name, BytesIO(corrupt))
                        self.assertEqual(failure.exception.status_code, 415)
                        self.assertEqual(failure.exception.detail["code"], "UNSUPPORTED_VIDEO_FORMAT")
            self.assertEqual(saved.storage_path.read_bytes(), data)
            self.assertEqual([p for p in storage.rglob("*") if p.is_file()], [saved.storage_path])


if __name__ == "__main__":
    unittest.main(verbosity=2)
