"""隔离演示站入口，按部署配置启用本地同济响应夹具。"""

import json
import logging

import httpx

from app import processing_authorization
from app.database import load_settings
from app.generation_providers import configured_processor
from app.main import create_app


def sample_tongji_response(request: httpx.Request) -> httpx.Response:
    messages = json.loads(request.content)["messages"]
    lines = json.loads(messages[1]["content"])
    if '{"chapters":' in messages[0]["content"]:
        content = {"chapters": [{
            "title": "合成视频演示", "summary": "用于展示课程视频生成、审核与通知流程。",
            "first": lines[0]["id"], "last": lines[-1]["id"],
        }]}
    else:
        content = {"subtitles": lines}
    return httpx.Response(200, json={"choices": [{
        "finish_reason": "stop", "message": {"content": json.dumps(content, ensure_ascii=False)},
    }]})


def create_demo_app():
    logger = logging.getLogger("app.generation_notifications")
    logger.addHandler(logging.StreamHandler())
    logger.setLevel(logging.INFO)
    logger.propagate = False

    settings = load_settings()
    transport = None
    if settings.get("QQ_DEMO_TONGJI_FIXTURE") == "1":
        settings["TONGJI_AGI_API_KEY"] = "local-demo-fixture"
        transport = httpx.MockTransport(sample_tongji_response)
    processor = configured_processor(
        settings, recipients_for=processing_authorization.recipients_for, transport=transport,
    )
    return create_app(generation_processor=processor)


app = create_demo_app()
