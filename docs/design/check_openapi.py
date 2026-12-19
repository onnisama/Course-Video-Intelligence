"""校验 OpenAPI 3.1 契约、文档内部引用及 JSON 响应示例。"""

import argparse
from collections.abc import Iterator, Mapping
from pathlib import Path
from urllib.parse import unquote

from openapi_schema_validator import OAS31Validator
from openapi_spec_validator import OpenAPIV31SpecValidator, validate
from openapi_spec_validator.readers import read_from_filename

HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


def local_references(node: object) -> Iterator[str]:
    if isinstance(node, Mapping):
        reference = node.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/"):
            yield reference
        for value in node.values():
            yield from local_references(value)
    elif isinstance(node, list):
        for value in node:
            yield from local_references(value)


def local_targets(spec: Mapping) -> dict[str, object]:
    # 结构校验未必访问每个内部引用。保留解析结果供公共响应和示例复用。
    targets = {}
    for reference in dict.fromkeys(local_references(spec)):
        target = spec
        try:
            for part in unquote(reference[2:]).split("/"):
                key = part.replace("~1", "/").replace("~0", "~")
                if isinstance(target, list):
                    if not key.isascii() or not key.isdecimal() or (len(key) > 1 and key.startswith("0")):
                        raise ValueError("Invalid array index")
                    target = target[int(key)]
                else:
                    target = target[key]
        except (IndexError, KeyError, TypeError, ValueError):
            raise ValueError(f"文档内部引用无法解析：{reference}") from None
        targets[reference] = target
    return targets


def dereference(obj: Mapping, targets: Mapping) -> Mapping:
    """只展开 OpenAPI 对象的内部引用。Schema 的递归引用由校验器处理。"""
    seen = set()
    while (ref := obj.get("$ref")) in targets:
        if ref in seen:
            raise ValueError(f"文档内部引用循环：{ref}")
        seen.add(ref)
        obj = targets[ref]
    return obj


def response_contents(spec: Mapping, targets: Mapping) -> Iterator[tuple[str, Mapping]]:
    for path, item in spec.get("paths", {}).items():
        if not path.startswith("/"):
            continue
        for method, operation in dereference(item, targets).items():
            if method not in HTTP_METHODS:
                continue
            for status, response in operation.get("responses", {}).items():
                if status.startswith("x-"):
                    continue
                content = dereference(response, targets).get("content", {})
                yield f"{method.upper()} {path} -> {status}", content


def examples(media: Mapping, targets: Mapping) -> Iterator[tuple[str, object]]:
    if "example" in media:
        yield "example", media["example"]
    for name, entry in media.get("examples", {}).items():
        example = dereference(entry, targets)
        # 显式的 null 也要校验。跳过仅提供 externalValue 的示例。
        if "value" in example:
            yield f"examples.{name}", example["value"]


def validate_response_examples(spec: Mapping, targets: Mapping) -> None:
    # 以整份契约为根，确保响应模型中嵌套的 #/components/schemas/... 仍可解析。
    root = OAS31Validator(spec, format_checker=OAS31Validator.FORMAT_CHECKER)
    for location, content in response_contents(spec, targets):
        for media_type, media in content.items():
            mime = media_type.partition(";")[0].strip().lower()
            if not (mime == "application/json" or mime.endswith("+json")) or "schema" not in media:
                continue
            validator = root.evolve(schema=media["schema"])
            for name, value in examples(media, targets):
                error = next(validator.iter_errors(value), None)
                if error is not None:
                    raise ValueError(
                        f"{location} {media_type} {name} {error.json_path}: {error.message}"
                    )


def validate_contract(path: Path) -> None:
    spec, base_uri = read_from_filename(str(path.resolve()))
    # 先报告失效的指针，避免结构校验器把整份契约写进异常信息。
    targets = local_targets(spec)
    validate(spec, base_uri=base_uri, cls=OpenAPIV31SpecValidator)
    validate_response_examples(spec, targets)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("contract", type=Path, nargs="?", default=Path(__file__).with_name("openapi.yaml"))
    path = parser.parse_args().contract
    try:
        validate_contract(path)
    except Exception as exc:
        raise SystemExit(f"{path.name}: {exc}") from None
    print(f"{path.name}: OK")


if __name__ == "__main__":
    main()
