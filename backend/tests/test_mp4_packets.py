"""TC-01-10 用真实媒体工具检验末包缺 1 字节的普通和分片 MP4。

本机有 FFmpeg 和 ffprobe 时随 pytest 运行。在仓库根目录用 PowerShell 也可单独运行
    docker build -t cvi-mp4-test backend
    Get-Content -Encoding UTF8 backend/tests/test_mp4_packets.py | docker run --rm -i --network none cvi-mp4-test python -
"""

from io import BytesIO
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.video_upload import VideoUploadError, save_video_upload


@unittest.skipUnless(which("ffmpeg") and which("ffprobe"), "需要 FFmpeg 和 ffprobe，亦可在后端镜像运行")
class TestMediaPackets(unittest.TestCase):
    def test_standard_mp4(self):
        # moov 前置，文件以媒体数据结束。
        self.check_last_packet("+faststart")

    def test_fragmented_mp4(self):
        # 省略可选的尾部索引，确保截去的是媒体包中的字节。
        self.check_last_packet("+frag_keyframe+empty_moov+default_base_moof+skip_trailer")

    def check_last_packet(self, movflags):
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
                with self.assertRaises(VideoUploadError) as failure:
                    save_video_upload(course_id, "short.mp4", BytesIO(data[:-1]))

            self.assertEqual(failure.exception.status_code, 415)
            self.assertEqual(failure.exception.detail["code"], "UNSUPPORTED_VIDEO_FORMAT")
            self.assertEqual(saved.storage_path.read_bytes(), data)
            self.assertEqual([p for p in storage.rglob("*") if p.is_file()], [saved.storage_path])


if __name__ == "__main__":
    unittest.main(verbosity=2)
