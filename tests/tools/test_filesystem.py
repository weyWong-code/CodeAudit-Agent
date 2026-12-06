"""验证文件工具的输出、只读边界及搜索降级行为。"""

import importlib
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

import pytest

from tools.filesystem import glob_files, grep_code, list_files, project_stats, read_file
from tools.langchain_adapter import create_filesystem_tools


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """建立包含中文、二进制和被忽略目录的临时项目。"""
    root = tmp_path / "project"
    root.mkdir()
    (root / "main.py").write_text("# 中文注释\nclass Example:\n    pass\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "app.js").write_text("const value = 1;\nconsole.log(value);\n", encoding="utf-8")
    (root / "src" / "nested").mkdir()
    (root / "src" / "nested" / "extra.py").write_text("VALUE = 2\n", encoding="utf-8")
    (root / "empty.txt").write_text("", encoding="utf-8")
    (root / "image.bin").write_bytes(b"\x00\xff\x01")
    for name in [".git", "node_modules", ".venv", "target", "build"]:
        (root / name).mkdir()
        (root / name / "hidden.py").write_text("SECRET = 1", encoding="utf-8")
    return root


def test_list_complete_structure(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    deep = project / "src" / "main" / "java" / "example" / "service"
    deep.mkdir(parents=True)
    (deep / "Service.java").write_text("class Service {}", encoding="utf-8")
    (project / "large.py").write_text("# source\n" * 300000, encoding="utf-8")
    (project / "legacy.java").write_bytes("// 中文".encode("gbk"))
    expected = {entry.relative_to(project).as_posix() for entry in project.rglob("*")}

    def reject_content_read(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("list_files should only inspect directory entries")

    monkeypatch.setattr(Path, "open", reject_content_read)
    result = list_files(project)
    assert result["success"]
    assert {item["path"] for item in result["data"]} == expected
    assert result["meta"] == {"total_entries": len(expected)}
    assert "image.bin" in expected
    assert ".git/hidden.py" in expected
    assert "src/main/java/example/service/Service.java" in expected


def test_list_returns_large_directory(tmp_path: Path) -> None:
    # 覆盖原来的条数上限和 JSON 长度上限。
    for index in range(600):
        (tmp_path / (f"{index:04d}_" + "x" * 180 + ".py")).touch()
    result = list_files(tmp_path)
    assert result["success"]
    assert len(result["data"]) == 600
    assert result["meta"] == {"total_entries": 600}


def test_list_subdirectory_and_empty_directory(project: Path) -> None:
    result = list_files(project, path=".git")
    assert result["data"] == [{"path": ".git/hidden.py", "type": "file", "depth": 1}]
    (project / "empty").mkdir()
    assert list_files(project, path="empty")["data"] == []
    assert list_files(project, path="main.py")["error"]["code"] == "INVALID_PATH"


def test_list_reports_directory_access_error(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = importlib.import_module("tools.filesystem.list_files")
    original_scandir = module.os.scandir

    def scan_directory(path: Path):
        if Path(path).name == "src":
            raise PermissionError("directory access denied")
        return original_scandir(path)

    monkeypatch.setattr(module.os, "scandir", scan_directory)
    result = list_files(project)
    assert not result["success"]
    assert result["data"] is None
    assert result["error"]["code"] == "IO_ERROR"


def test_read_range_and_unicode(project: Path) -> None:
    result = read_file(project, "main.py", start_line=1, end_line=2)
    assert result["data"]["lines"] == [{"line": 1, "content": "# 中文注释"}, {"line": 2, "content": "class Example:"}]
    assert result["data"]["total_lines"] == 3
    assert read_file(project, "main.py", start_line=99)["data"]["lines"] == []
    assert read_file(project, "empty.txt")["data"]["lines"] == []


def test_read_limits_and_encoding(project: Path) -> None:
    assert read_file(project, "main.py", max_bytes=2)["error"]["code"] == "FILE_TOO_LARGE"
    result = read_file(project, "main.py", max_chars=3)
    assert result["meta"]["truncated"]
    assert result["data"]["lines"][0]["content"] == "# 中"
    assert read_file(project, "image.bin")["error"]["code"] == "BINARY_FILE"
    (project / "legacy.txt").write_bytes(b"\xff\xfe")
    assert read_file(project, "legacy.txt")["error"]["code"] == "UNSUPPORTED_ENCODING"
    (project / "bom.txt").write_text("中文", encoding="utf-8-sig")
    assert read_file(project, "bom.txt")["data"]["lines"][0]["content"] == "中文"


def test_glob_recursive_patterns(project: Path) -> None:
    assert glob_files(project, "*.py")["data"] == ["main.py", "src/nested/extra.py"]
    assert glob_files(project, "**/*.py")["data"] == ["main.py", "src/nested/extra.py"]
    assert glob_files(project, "src/**/*.js")["data"] == ["src/app.js"]
    assert glob_files(project, "app.js")["data"] == ["src/app.js"]
    assert glob_files(project, "*.java")["data"] == []


@pytest.mark.parametrize("tool,kwargs", [
    (list_files, {}), (read_file, {}), (glob_files, {"pattern": "*"}),
    (grep_code, {"query": "secret"}), (project_stats, {}),
])
def test_reject_parent_escape(project: Path, tool: Callable[..., dict[str, Any]], kwargs: dict[str, Any]) -> None:
    result = tool(project, path="../secret.txt", **kwargs)
    assert result["error"]["code"] == "PATH_OUTSIDE_ROOT"


def test_reject_absolute_escape_and_ignored_path(project: Path) -> None:
    outside = project.parent / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    assert read_file(project, str(outside))["error"]["code"] == "PATH_OUTSIDE_ROOT"
    assert read_file(project, ".git/hidden.py")["error"]["code"] == "IGNORED_PATH"
    assert read_file(project, "missing.txt")["success"] is False


def test_link_escape(project: Path) -> None:
    outside = project.parent / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = project / "linked"
    if os.name == "nt":
        # Windows junction 无需创建符号链接的管理员权限。
        process = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True, check=False)
        assert process.returncode == 0
    else:
        link.symlink_to(outside, target_is_directory=True)
    try:
        assert read_file(project, "linked/secret.txt")["error"]["code"] == "SYMLINK_NOT_ALLOWED"
        assert "linked/secret.txt" not in glob_files(project, "*")["data"]
        assert grep_code(project, "secret")["data"] == []
        result = list_files(project)
        entries = {item["path"]: item for item in result["data"]}
        assert entries["linked"]["type"] in {"junction", "symlink"}
        assert "linked/secret.txt" not in entries
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


@pytest.mark.parametrize("fallback", [False, True])
def test_search_backends(project: Path, monkeypatch: pytest.MonkeyPatch, fallback: bool) -> None:
    module = importlib.import_module("tools.filesystem.grep_code")
    if fallback:
        monkeypatch.setattr(module.shutil, "which", lambda name: None)
    elif not shutil.which("rg"):
        pytest.skip("本机未安装 ripgrep")
    result = grep_code(project, "value", case_sensitive=False)
    assert result["success"]
    assert [(item["path"], item["line"]) for item in result["data"]] == [("src/app.js", 1), ("src/app.js", 2), ("src/nested/extra.py", 1)]
    assert result["meta"]["backend"] == ("python" if fallback else "ripgrep")
    assert grep_code(project, r"class\s+\w+", regex=True)["data"][0]["line"] == 2
    assert grep_code(project, "中文")["data"][0]["line"] == 1
    assert grep_code(project, "SECRET")["data"] == []
    assert grep_code(project, "console.log", pattern="*.js")["data"][0]["line"] == 2


def test_search_invalid_and_advanced_regex(project: Path) -> None:
    assert grep_code(project, "[", regex=True)["error"]["code"] == "INVALID_REGEX"
    result = grep_code(project, r"class(?= Example)", regex=True)
    assert result["success"]
    assert result["meta"]["backend"] == "python"


def test_result_limits(project: Path) -> None:
    for result in [glob_files(project, "*.py", max_results=1), grep_code(project, "value", case_sensitive=False, max_results=1)]:
        assert len(result["data"]) == 1
        assert result["meta"]["truncated"]


def test_stats(project: Path) -> None:
    result = project_stats(project)
    assert result["data"]["file_count"] == 4
    assert result["data"]["total_lines"] == 6
    assert result["data"]["code_lines"] == 6
    assert result["data"]["languages"]["Python"]["files"] == 2
    assert result["data"]["languages"]["JavaScript"]["lines"] == 2
    assert result["meta"]["skipped"]["BINARY_FILE"] == 1


def test_invalid_arguments(project: Path) -> None:
    results = [read_file(project, "main.py", start_line=0), read_file(project, "main.py", start_line=3, end_line=1), glob_files(project, "../*"), grep_code(project, ""), grep_code(project, "x", max_results=501)]
    assert all(result["error"]["code"] == "INVALID_ARGUMENT" for result in results)


def test_langchain_adapter_and_read_only(project: Path) -> None:
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    tools = {tool.name: tool for tool in create_filesystem_tools(project)}
    inputs = {"list_files": {}, "read_file": {"path": "main.py"}, "glob_files": {"pattern": "*.py"}, "grep_code": {"query": "class"}, "project_stats": {}}
    for name, arguments in inputs.items():
        assert "root" not in tools[name].args
        assert tools[name].invoke(arguments)["success"]
    assert set(tools["list_files"].args) == {"path"}
    after = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    assert before == after


def test_scan_and_read_budgets(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    common = importlib.import_module("tools.filesystem.common")
    monkeypatch.setattr(common, "MAX_ENTRIES", 2)
    assert list_files(project)["meta"]["total_entries"] > 2
    monkeypatch.setattr(common, "MAX_TOTAL_BYTES", 1)
    assert project_stats(project)["meta"]["truncated"]


def test_many_binary_files_do_not_exhaust_budget(project: Path) -> None:
    for index in range(20):
        (project / f"binary{index}.dat").write_bytes(b"\x00\x01")
    result = project_stats(project)
    assert result["data"]["file_count"] == 4
    assert result["meta"]["skipped"]["BINARY_FILE"] == 21
    assert not result["meta"]["truncated"]


def test_long_search_output_is_truncated(project: Path) -> None:
    (project / "long.txt").write_text(("match" + "x" * 2000 + "\n") * 200, encoding="utf-8")
    result = grep_code(project, "match", pattern="long.txt", max_results=200)
    assert result["success"]
    assert result["meta"]["truncated"]
    assert result["data"][0]["content_truncated"]
    assert len(result["data"]) < 200


def test_colons_and_missing_final_newline(project: Path) -> None:
    (project / "a.txt").write_text("match:one", encoding="utf-8")
    (project / "b.txt").write_text("first\nmatch:two", encoding="utf-8")
    result = grep_code(project, "match:", pattern="*.txt")
    assert [(item["path"], item["line"], item["content"]) for item in result["data"]] == [("a.txt", 1, "match:one"), ("b.txt", 2, "match:two")]
