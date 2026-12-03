from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path
from typing import Literal, cast

from mineru.parser import MinerUParser, ParseResult
from mineru.parser.writer import FileBasedDataWriter
from mineru.render import render_content_list_v2

from .mineru_runner import CONTENT_LIST, MIDDLE_JSON, TIERS
from .util import atomic_write_json


def main() -> None:
    parser = ArgumentParser(description="通过本地 MinerU SDK 解析整份 PDF。")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("tier", choices=TIERS)
    args = parser.parse_args()
    tier = cast(Literal["flash", "basic", "standard", "advanced"], args.tier)
    with MinerUParser(tier=tier) as mineru:
        result = mineru.parse(args.source, page_range="all")
        result.save(FileBasedDataWriter(str(args.output)))
    stored = ParseResult.from_json((args.output / MIDDLE_JSON).read_text(encoding="utf-8"))
    atomic_write_json(args.output / CONTENT_LIST, render_content_list_v2(stored.middle_json))


if __name__ == "__main__":
    main()
