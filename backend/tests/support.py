"""课程与权限测试的账号和课程构造辅助。"""

from datetime import UTC, datetime
from uuid import uuid4

from app import auth, courses, models

_UPLOADED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def add_user(engine, username, *, active=True, can_create_course=False):
    identity = auth.UserIdentity(id=uuid4(), username=username)
    with engine.begin() as connection:
        connection.execute(
            models.users.insert().values(
                **identity.model_dump(),
                password_hash="fixture-hash",
                is_active=active,
                can_create_course=can_create_course,
            )
        )
    return identity


def add_course(engine, teacher):
    return courses.create_course(engine, teacher.id, f"合成课程 {uuid4().hex[:8]}")


def add_member(engine, course_id, role, granted_by):
    member = add_user(engine, f"member-{uuid4().hex[:8]}")
    courses.grant_course_role(engine, course_id, member.id, role, granted_by.id)
    return member


def add_video(
    engine, course_id, uploader_id, *, video_id=None, uploaded_at=_UPLOADED_AT, status="draft", size_bytes=1024,
):
    video_id = video_id or uuid4()
    filename = f"lecture-{video_id.hex[-6:]}.mp4"
    with engine.begin() as connection:
        connection.execute(
            models.videos.insert().values(
                video_id=video_id, course_id=course_id, uploaded_by=uploader_id,
                title=filename.removesuffix(".mp4"), original_filename=filename, uploaded_at=uploaded_at,
                video_status=status, size_bytes=size_bytes, media_type="video/mp4", storage_key=f"{course_id}/{video_id}.mp4",
            )
        )
    return video_id


def mp4_probe_report(
    *, brand="isom", video_codec="h264", audio_codec="aac", fragmented=False, audio_readable="40", packet_flags="K_",
):
    """构造 FFprobe compact 记录，独立控制声明包数和最后一个包的标记。"""
    video_expected, audio_expected = ("N/A", "N/A") if fragmented else ("20", "40")
    return (
        "packet|flags=K_\n"
        f"packet|flags={packet_flags}\n"
        f"stream|codec_name={video_codec}|codec_type=video|nb_frames={video_expected}"
        "|nb_read_packets=20|disposition:attached_pic=0\n"
        f"stream|codec_name={audio_codec}|codec_type=audio|nb_frames={audio_expected}"
        f"|nb_read_packets={audio_readable}|disposition:attached_pic=0\n"
        f"format|tag:major_brand={brand}\n"
    )
