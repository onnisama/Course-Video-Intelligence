"""校验组内 OpenAPI 契约及其文档内部引用。"""

import argparse
from collections.abc import Iterator, Mapping
from pathlib import Path
from urllib.parse import unquote

from openapi_spec_validator import OpenAPIV31SpecValidator, validate
from openapi_spec_validator.readers import read_from_filename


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


def validate_contract(path: Path) -> None:
    spec, base_uri = read_from_filename(str(path.resolve()))
    validate(spec, base_uri=base_uri, cls=OpenAPIV31SpecValidator)

    # OpenAPI 结构校验未必会访问 Schema Object 中的每个内部引用。
    for reference in local_references(spec):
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
