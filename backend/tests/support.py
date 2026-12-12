"""课程与权限测试的账号和课程构造辅助。"""

from uuid import uuid4

from app import auth, courses, models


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
