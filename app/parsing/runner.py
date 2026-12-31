from __future__ import annotations

import multiprocessing
import tempfile
from pathlib import Path

from app.config import Settings
from app.parsing.markitdown_parser import MarkItDownParser


class ParserExecutionError(RuntimeError):
    """The isolated parser process failed."""


class ParseTimeoutError(ParserExecutionError):
    """The isolated parser process exceeded its deadline."""


def _child_entry(
    original_path: str,
    output_path: str,
    error_path: str,
    settings: Settings,
) -> None:
    try:
        markdown = MarkItDownParser(settings).parse(Path(original_path))
        with open(output_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(markdown)
    except BaseException as exc:
        message = f"{type(exc).__name__}: {exc}"[:1200]
        try:
            Path(error_path).write_text(message, encoding="utf-8")
        except OSError:
            pass


def run_parser_subprocess(
    path: Path,
    settings: Settings,
    timeout_seconds: float | None = None,
) -> str:
    """Parse in a spawned process so a timeout can terminate the whole attempt."""
    timeout = timeout_seconds if timeout_seconds is not None else settings.parse_timeout_seconds
    context = multiprocessing.get_context("spawn")
    with tempfile.TemporaryDirectory(prefix="kb-parse-") as temp:
        output_path = Path(temp) / "parsed.out"
        error_path = Path(temp) / "error.txt"
        process = context.Process(
            target=_child_entry,
            args=(str(path), str(output_path), str(error_path), settings),
            name="kb-parser",
        )
        process.start()
        exitcode: int | None = None
        try:
            process.join(timeout)
            if process.is_alive():
                process.terminate()
                process.join(5)
                if process.is_alive():
                    process.kill()
                    process.join(5)
                raise ParseTimeoutError(f"解析超时（{timeout:g} 秒）")
        except BaseException:
            if process.is_alive():
                process.terminate()
                process.join(5)
                if process.is_alive():
                    process.kill()
                    process.join(5)
            raise
        finally:
            if process.is_alive():
                process.kill()
                process.join(1)
            exitcode = process.exitcode
            process.close()

        if output_path.exists():
            return output_path.read_text(encoding="utf-8")
        if error_path.exists():
            raise ParserExecutionError(error_path.read_text(encoding="utf-8"))
        raise ParserExecutionError(
            f"解析进程异常退出（退出码 {exitcode}）"
        )
