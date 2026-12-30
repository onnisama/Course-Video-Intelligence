"""隔离压测站（#33）应用入口。

默认模式（PERF_MOCK_GENERATION=0）：
- 不配置任何外部 AI 服务，不读取第三方凭据，完整复用生产 FastAPI 路由、鉴权、权限与检索路径。

生成干扰对照模式（PERF_MOCK_GENERATION=1）：
- 按 PERF_MOCK_PROCESSOR=module:attr 动态加载位于 deploy/perf/mock/ 下的本地 Mock 处理器工厂
  或处理器对象（支持 callable(settings) -> GenerationProcessor，或直接提供 GenerationProcessor）。
- 启用开关后若未配置有效处理器则启动即报错（fail-closed），避免静默退化为空处理器。
"""

from __future__ import annotations

import importlib
import inspect
import logging
from typing import Any

from fastapi import FastAPI

from app.database import load_settings
from app.generation_worker import GenerationProcessor
from app.main import create_app

_LOG = logging.getLogger(__name__)
_MOCK_FLAG_ENV = "PERF_MOCK_GENERATION"
_MOCK_PROCESSOR_ENV = "PERF_MOCK_PROCESSOR"


def _resolve_mock_processor(spec: str, settings: dict[str, str | None]) -> GenerationProcessor:
    spec = spec.strip()
    if ":" not in spec:
        raise RuntimeError(
            f"{_MOCK_PROCESSOR_ENV} 须采用 'module:attr' 格式（例如 'mock_generation:build_processor'），"
            f"当前值：{spec!r}。"
        )
    module_name, attr_name = spec.split(":", 1)
    if not module_name.strip() or not attr_name.strip():
        raise RuntimeError(f"{_MOCK_PROCESSOR_ENV} 不能为空模块或空属性：{spec!r}。")

    module = importlib.import_module(module_name.strip())
    target: Any = getattr(module, attr_name.strip())
    if not callable(target):
        raise RuntimeError(f"{spec!r} 不是可调用对象，无法作为 Mock 处理器或处理器工厂。")

    signature = inspect.signature(target)
    params = signature.parameters
    # 若签名含 engine 与 check_send 关键字参数，视为 GenerationProcessor 本身；否则视为工厂函数。
    if "engine" in params and "check_send" in params:
        return target

    if len(params) == 0:
        processor = target()
    else:
        processor = target(settings)
    if not callable(processor):
        raise RuntimeError(f"{spec!r} 返回的对象不可调用，无法作为 GenerationProcessor。")
    return processor


def create_perf_app(settings: dict[str, str | None] | None = None) -> FastAPI:
    resolved = load_settings() if settings is None else dict(settings)
    flag = (resolved.get(_MOCK_FLAG_ENV) or "0").strip()
    if flag not in {"0", "1"}:
        raise RuntimeError(f"{_MOCK_FLAG_ENV} 仅允许 '0' 或 '1'，当前值：{flag!r}。")

    processor: GenerationProcessor | None = None
    if flag == "1":
        spec = (resolved.get(_MOCK_PROCESSOR_ENV) or "").strip()
        if not spec:
            raise RuntimeError(
                f"已开启 {_MOCK_FLAG_ENV}=1，但未设置 {_MOCK_PROCESSOR_ENV}（例如 'mock_generation:build_processor'）。"
            )
        processor = _resolve_mock_processor(spec, resolved)
        _LOG.info("已启用隔离压测 Mock 生成处理器：%s", spec)

    return create_app(generation_processor=processor)


app = create_perf_app()
