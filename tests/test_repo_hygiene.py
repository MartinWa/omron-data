import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools.check_no_private_data import (
    MAX_SCAN_BYTES,
    PNG_SIGNATURE,
    candidate_files,
    content_violations,
    find_violations,
    main,
    untracked_paths,
)

ROOT = Path(__file__).resolve().parents[1]

IMAGE_PROVIDED = frozenset({"OMRON_DEBUG", "OMRON_DB_PATH", "OMRON_STATIC_ROOT", "OMRON_VERSION"})
COMPOSE_ONLY = frozenset({"OMRON_IMAGE", "OMRON_HOST_PORT", "OMRON_NETWORK"})
FILE_SETTINGS = frozenset({"OMRON_SECRET_KEY_FILE"})
UNUSABLE_SECRET_KEYS = frozenset(
    {
        "django-insecure-local-development-only",
        "replace-with-a-long-random-value",
        "dev-only-insecure-key-0000000000000000",
    }
)
ENV_LINE = re.compile(r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)=(?P<value>.*)$")
COMPOSE_ENTRY = re.compile(r"^\s+-\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*$")
TOP_LEVEL = re.compile(r"^(?P<key>[A-Za-z_][A-Za-z0-9_-]*):(?:\s|$)")
PINNED_ACTION = re.compile(
    r"^\s+uses: (?P<action>\S+)@(?P<sha>[0-9a-f]{40}) # v(?P<version>\S+)$", re.MULTILINE
)
YAML_FILES = (
    "compose.yaml",
    "compose.host-port.yaml",
    "compose.proxy-network.yaml",
    "compose.local-build.yaml",
    "compose.development.yaml",
)


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def ignore_patterns(name: str) -> list[str]:
    return [line.strip() for line in read(name).splitlines() if line.strip()]


def example_entries() -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in read(".env.example").splitlines():
        match = ENV_LINE.match(line.strip())
        if match is not None:
            entries[match.group("name")] = match.group("value").strip()
    return entries


def documented_names() -> set[str]:
    return {name for name in example_entries() if name.startswith("OMRON_")}


def settings_names() -> set[str]:
    return set(re.findall(r"OMRON_[A-Z_]+", read("omron_data/settings.py")))


def compose_environment() -> list[str]:
    found: list[str] = []
    inside = False
    for line in read("compose.yaml").splitlines():
        if line.strip() == "environment:":
            inside = True
            continue
        if not inside:
            continue
        match = COMPOSE_ENTRY.match(line)
        if match is None:
            break
        found.append(match.group("name"))
    return found


def production_stage() -> str:
    dockerfile = read("Dockerfile")
    return dockerfile[dockerfile.index("FROM runtime-base AS production") :]


def yaml_problems(text: str) -> list[str]:
    problems: list[str] = []
    if "\t" in text:
        problems.append("tab character")
    if not text.endswith("\n"):
        problems.append("missing final newline")
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent % 2:
            problems.append(f"line {number}: odd indentation")
        if not stripped.startswith("- ") and TOP_LEVEL.match(stripped) is None:
            problems.append(f"line {number}: neither a mapping nor a sequence entry")
    return problems


def test_gitignore_starts_with_the_private_directories():
    patterns = ignore_patterns(".gitignore")

    assert patterns[:2] == ["planning/", "reference/"]
    for required in (
        "data/",
        ".data/",
        "*.sqlite3-*",
        "*.backup*",
        "*.bak",
        "*.csv",
        ".venv/",
        "staticfiles/",
    ):
        assert required in patterns


def test_dockerignore_excludes_the_same_private_paths():
    patterns = ignore_patterns(".dockerignore")

    assert patterns[:2] == [".git", ".gitignore"]
    for required in (
        "planning/",
        "reference/",
        ".data/",
        "data/",
        ".venv/",
        "staticfiles/",
        "*.csv",
        "*.sqlite3",
        "*.sqlite3-*",
        ".env",
        ".env.*",
    ):
        assert required in patterns
    assert "!.env.example" in patterns


def test_example_environment_lists_only_variables_the_code_reads():
    names = documented_names()

    assert "OMRON_IMAGE" in names
    assert names - COMPOSE_ONLY - FILE_SETTINGS <= settings_names()
    assert names & {"OMRON_DEBUG", "OMRON_DB_PATH", "OMRON_PORT"} == set()


def test_every_operator_setting_of_the_settings_module_is_documented():
    missing = settings_names() - IMAGE_PROVIDED - documented_names()

    assert missing == set()


def test_example_environment_starts_with_the_values_that_have_no_default():
    listed = [line.split("=", 1)[0] for line in read(".env.example").splitlines() if "=" in line]

    assert listed[:3] == ["OMRON_SECRET_KEY", "OMRON_ALLOWED_HOSTS", "OMRON_IMAGE"]


def test_example_secret_key_is_empty_or_a_rejected_placeholder():
    value = example_entries()["OMRON_SECRET_KEY"]

    assert value == "" or value in UNUSABLE_SECRET_KEYS


def test_example_secret_key_cannot_start_a_production_container():
    value = example_entries()["OMRON_SECRET_KEY"]
    environment = {key: item for key, item in os.environ.items() if not key.startswith("OMRON_")}
    environment.update(
        {
            "PYTHONPATH": str(ROOT),
            "OMRON_SECRET_KEY": value,
            "DJANGO_SETTINGS_MODULE": "omron_data.settings",
        }
    )

    result = subprocess.run(
        [sys.executable, "-c", "import omron_data.settings"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0, result.stdout
    assert b"OMRON_SECRET_KEY" in result.stderr, result.stderr


POLYFORM_NONCOMMERCIAL_1_0_0_SHA256 = (
    "df23779e856a6e0136819f4072e903a9edcd091cbe4526e59e0fa6c4ec44bdd1"
)


def test_the_license_is_the_verbatim_polyform_noncommercial_text():
    text = read("LICENSE")
    headings = [line[3:] for line in text.splitlines() if line.startswith("## ")]
    digest = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()

    assert text.splitlines()[0] == "# PolyForm Noncommercial License 1.0.0", (
        "LICENSE: title line is not the PolyForm Noncommercial 1.0.0 one"
    )
    assert "<https://polyformproject.org/licenses/noncommercial/1.0.0>" in text, (
        "LICENSE: the canonical polyformproject.org URL is missing"
    )
    assert headings == [
        "Acceptance",
        "Copyright License",
        "Distribution License",
        "Notices",
        "Changes and New Works License",
        "Patent License",
        "Noncommercial Purposes",
        "Personal Uses",
        "Noncommercial Organizations",
        "Fair Use",
        "No Other Rights",
        "Patent Defense",
        "Violations",
        "No Liability",
        "Definitions",
    ], f"LICENSE: section headings differ: {headings}"
    assert digest == POLYFORM_NONCOMMERCIAL_1_0_0_SHA256, (
        "LICENSE: the stripped text is not the canonical PolyForm Noncommercial 1.0.0 "
        "one published at polyformproject/polyform-licenses tag 1.0.0, whose sha256 is "
        f"{POLYFORM_NONCOMMERCIAL_1_0_0_SHA256}"
    )


def test_the_notice_carries_the_trademark_disclaimer():
    assert "not affiliated with, endorsed by or sponsored by OMRON" in read("NOTICE"), (
        "NOTICE: the trademark disclaimer is missing"
    )


def test_the_security_policy_names_the_private_advisory_url():
    assert "https://github.com/MartinWa/omron-data/security/advisories/new" in read(
        "SECURITY.md"
    ), "SECURITY.md: the private advisory URL is missing"


PLACEHOLDER = re.compile(
    r"\[\s*(?:full name|name|company|entity|title|date|signature|email|address|x)\s*\]",
    re.IGNORECASE,
)


def test_the_cla_has_no_unfilled_placeholders():
    text = read("CLA.md")
    found = PLACEHOLDER.search(text)

    assert found is None, f"CLA.md: unfilled placeholder {found.group(0)!r}"
    assert "{{" not in text, "CLA.md: {{ template marker"
    assert "}}" not in text, "CLA.md: }} template marker"


def test_production_compose_passes_environment_names_without_values():
    entries = compose_environment()

    assert "OMRON_SECRET_KEY" in entries
    assert "OMRON_TIME_ZONE" in entries
    for entry in entries:
        assert "${" not in entry
        assert "=" not in entry


def test_production_compose_takes_the_database_path_from_the_image():
    text = read("compose.yaml")

    assert "OMRON_DB_PATH" not in text
    assert "OMRON_STATIC_ROOT" not in text
    assert "OMRON_DEBUG" not in text
    assert "OMRON_PORT" not in text
    assert "env_file" not in text
    assert "build:" not in text


def test_production_compose_hardens_the_container():
    text = read("compose.yaml")

    for hardening in (
        "read_only: true",
        "cap_drop",
        "no-new-privileges:true",
        "init: true",
        "stop_grace_period: 30s",
        "tmpfs:",
        "max-size",
        'user: "${PUID:-1000}:${PGID:-1000}"',
        'name: "${OMRON_NETWORK:-omron-data}"',
        "- ./data:/app/data",
    ):
        assert hardening in text


def test_overlays_cover_the_documented_patterns():
    host_port = read("compose.host-port.yaml")
    proxy_network = read("compose.proxy-network.yaml")
    local_build = read("compose.local-build.yaml")
    development = read("compose.development.yaml")

    assert '"127.0.0.1:${OMRON_HOST_PORT:-8000}:8000"' in host_port
    assert "external: true" in proxy_network
    assert 'name: "${PROXY_NETWORK:?Set the existing private proxy network}"' in proxy_network
    assert "image: omron-data:local" in local_build
    assert "pull_policy: build" in local_build
    assert "target: production" in local_build
    assert "OMRON_IMAGE" not in local_build
    assert "target: development" in development
    assert "type: bind" in development
    assert "env_file" not in development


def test_compose_files_are_well_formed():
    for name in YAML_FILES:
        text = read(name)

        assert yaml_problems(text) == [], name
        top_level = {
            match.group("key")
            for line in text.splitlines()
            if (match := TOP_LEVEL.match(line)) is not None
        }
        assert top_level <= {"name", "networks", "secrets", "services", "volumes"}, name


def test_production_image_is_unprivileged_and_has_a_healthcheck():
    stage = production_stage()

    assert "USER 1000:1000" in stage
    assert "HEALTHCHECK" in stage
    assert "tools/healthcheck.py" in stage
    assert "/app/data" in stage
    assert "collectstatic" in stage


def test_production_image_copies_the_directories_the_settings_need():
    stage = production_stage()

    for needed in (
        "COPY manage.py /app/manage.py",
        "COPY omron_data /app/omron_data",
        "COPY parsing /app/parsing",
        "COPY records /app/records",
        "COPY templates /app/templates",
    ):
        assert needed in stage
    assert "pyproject.toml" in stage
    assert "OMRON_STATIC_ROOT=/app/staticfiles" in stage


def test_image_is_multi_stage_and_needs_no_pip_at_runtime():
    dockerfile = read("Dockerfile")

    assert "AS uv-tool" in dockerfile
    assert "AS os-base" in dockerfile
    assert "AS development" in dockerfile
    assert "AS production" in dockerfile
    assert "uv sync --locked" in dockerfile
    assert "pip install" not in dockerfile
    assert "ARG OMRON_VERSION" in dockerfile
    assert "ENV OMRON_VERSION=${OMRON_VERSION}" in dockerfile
    assert dockerfile.rstrip().endswith('CMD ["python", "-m", "tools.serve"]')


def test_a_release_builds_from_scratch_so_its_os_packages_are_current():
    release = read(".github/workflows/release.yml")
    continuous = read(".github/workflows/ci.yml")

    assert release.count("no-cache: true") == release.count("docker/build-push-action")
    assert "no-cache: true" not in continuous
    for text in (release, continuous, read("Dockerfile")):
        assert "OS_PACKAGE_DATE" not in text
        assert "os-package-date" not in text


def test_operational_tools_use_the_standard_library_only():
    healthcheck = read("tools/healthcheck.py")
    serve = read("tools/serve.py")
    production = read("tools/check_production.py")

    assert "/api/v1/readyz" in healthcheck
    assert 'os.environ.get("OMRON_PORT"' in healthcheck
    assert "TIMEOUT_SECONDS = 3.0" in healthcheck
    assert "status != 200" in healthcheck
    assert "from omron_data.wsgi import application" in serve
    assert 'positive_int("OMRON_THREADS"' in serve
    assert "threads=" in serve
    assert "verify_proxy_configuration()" in serve
    assert 'verify_database_is_not_newer()\n    call_command("migrate"' in serve, (
        "the downgrade guard runs before migrate"
    )
    for gate in (
        "settings.DEBUG",
        "check_trusted_proxy",
        "check_allowed_hosts",
        'probe_database(connections["default"])',
    ):
        assert gate in production


def test_private_data_scan_allows_source_files():
    paths = ["README.md", "pyproject.toml", "uv.lock", "omron_data/settings.py", ".env.example"]

    assert find_violations(paths) == []


def test_a_database_backup_is_ignored_and_refused_by_name():
    patterns = ignore_patterns(".gitignore")
    docker = ignore_patterns(".dockerignore")
    name = "db.sqlite3.backup-20261126-135446"

    assert "*.backup*" in patterns
    assert "*.backup*" in docker
    assert find_violations([name]) == [name]
    assert find_violations(["docs/backup-and-recovery.md"]) == []


def test_private_data_scan_rejects_private_files():
    paths = [
        "export.csv",
        "state.db",
        "state.db-wal",
        "db.sqlite3-wal",
        ".env",
        ".env.local",
        "token.txt",
        "api-token.json",
        "planning/plan.md",
        "reference/init.sql",
        "db.sqlite3.backup-20261126-135446",
        "omron.sqlite3.bak",
        "history.db.backup",
    ]

    assert find_violations(paths) == sorted(paths)


def test_private_data_scan_flags_private_content(tmp_path):
    sample = tmp_path / "notes.md"
    email = "real.person" + "@" + "corp.example"
    host_path = "C:" + "\\Users\\someone\\export.csv"
    bearer = "Bearer " + "sk-0123456789abcdefghij"
    sample.write_text(f"contact {email}\npath {host_path}\nauth {bearer}\n", encoding="utf-8")

    assert content_violations([str(sample)]) == [
        f"{sample}:1: email address",
        f"{sample}:2: absolute host path",
        f"{sample}:3: bearer token",
    ]


def test_private_data_scan_allows_synthetic_examples(tmp_path):
    sample = tmp_path / "notes.md"
    sample.write_text(
        "user@example.com\nhttps://omron.example.com/api/v1/healthz\neditor:/home/developer\n",
        encoding="utf-8",
    )

    assert content_violations([str(sample)]) == []


def test_private_data_scan_honours_the_allow_marker(tmp_path):
    sample = tmp_path / "notes.md"
    email = "real.person" + "@" + "corp.example"
    sample.write_text(f"contact {email}  <!-- hygiene: allow -->\n", encoding="utf-8")

    assert content_violations([str(sample)]) == []


def test_private_data_scan_passes_on_this_tree():
    files = candidate_files(ROOT)

    assert find_violations(files) == []
    assert content_violations(files) == []


def test_private_data_scan_flags_cloud_and_chat_tokens(tmp_path):
    sample = tmp_path / "notes.md"
    aws = "AKIA" + "IOSFODNN7EXAMPLE"
    github = "ghp_" + "a" * 36
    slack = "xoxb-" + "123456789012-abcdefgh"
    assigned = "password" + ' = "' + "a" * 32 + '"'
    sample.write_text(f"{aws}\n{github}\n{slack}\n{assigned}\n", encoding="utf-8")

    assert content_violations([str(sample)]) == [
        f"{sample}:1: AWS access key",
        f"{sample}:2: GitHub token",
        f"{sample}:3: Slack token",
        f"{sample}:4: assigned secret",
    ]


def test_private_data_scan_flags_the_host_paths_of_a_server(tmp_path):
    sample = tmp_path / "notes.md"
    roots = ("root", "srv", "mnt")
    sample.write_text("".join(f"/{name}/exports\n" for name in roots), encoding="utf-8")

    assert content_violations([str(sample)]) == [
        f"{sample}:{number}: absolute host path" for number in (1, 2, 3)
    ]


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + kind + data + b"\x00\x00\x00\x00"


def test_private_data_scan_flags_image_metadata(tmp_path):
    png = tmp_path / "photo.png"
    png.write_bytes(
        PNG_SIGNATURE + png_chunk(b"tEXt", b"Comment\x00synthetic") + png_chunk(b"IEND", b"")
    )
    jpeg = tmp_path / "photo.jpg"
    jpeg.write_bytes(b"\xff\xd8\xff\xe1" + b"Exif\x00\x00" + b"\xff\xd9")

    assert content_violations([str(png), str(jpeg)]) == [
        f"{png}: PNG tEXt metadata chunk",
        f"{jpeg}: JPEG Exif metadata",
    ]


def git_init(directory: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=directory, check=True)  # noqa: S607


def commit_all(directory: Path) -> None:
    subprocess.run(["git", "add", "-A"], cwd=directory, check=True)  # noqa: S607
    subprocess.run(  # noqa: S603
        [  # noqa: S607
            "git",
            "-c",
            "user.email=nobody@example.com",
            "-c",
            "user.name=Hygiene Check",
            "commit",
            "-q",
            "-m",
            "fixture",
        ],
        cwd=directory,
        check=True,
    )


def test_the_untracked_scan_lists_only_files_git_does_not_ignore(tmp_path, monkeypatch):
    git_init(tmp_path)
    (tmp_path / ".gitignore").write_text("*.csv\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("readings\n", encoding="utf-8")
    (tmp_path / "export.csv").write_text("time,pulse\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert sorted(untracked_paths()) == [".gitignore", "notes.md"]


def test_the_untracked_scan_reuses_the_name_and_content_checks(tmp_path, monkeypatch):
    git_init(tmp_path)
    (tmp_path / "laptop-token.txt").write_text("a synthetic secret\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert main(["--untracked"]) == 1


def test_the_default_scan_walks_the_working_tree(tmp_path, monkeypatch):
    (tmp_path / "state.db").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert main([]) == 1


def test_a_committed_pdf_is_refused_by_name():
    assert find_violations(["invoice.pdf", "docs/report.PDF"]) == [
        "docs/report.PDF",
        "invoice.pdf",
    ]


def test_an_image_above_the_read_limit_is_still_inspected(tmp_path):
    png = tmp_path / "huge.png"
    png.write_bytes(
        PNG_SIGNATURE
        + png_chunk(b"prVt", b"\x00" * (MAX_SCAN_BYTES + 1))
        + png_chunk(b"tEXt", b"Comment\x00synthetic")
        + png_chunk(b"IEND", b"")
    )

    assert content_violations([str(png)]) == [f"{png}: PNG tEXt metadata chunk"]


def test_a_large_jpeg_is_streamed_to_its_exif_marker(tmp_path):
    jpeg = tmp_path / "huge.jpg"
    jpeg.write_bytes(b"\xff\xd8" + b"\x00" * (MAX_SCAN_BYTES + 1) + b"Exif\x00\x00" + b"\xff\xd9")

    assert content_violations([str(jpeg)]) == [f"{jpeg}: JPEG Exif metadata"]


def test_text_beyond_two_megabytes_is_still_scanned(tmp_path):
    notes = tmp_path / "notes.md"
    email = "real.person" + "@" + "corp.example"
    filler = "readings\n" * (MAX_SCAN_BYTES // 8)
    notes.write_text(filler + f"contact {email}\n", encoding="utf-8")

    assert content_violations([str(notes)]) == [
        f"{notes}:{filler.count(chr(10)) + 1}: email address"
    ]


def test_an_over_long_line_is_reported_instead_of_dropped(tmp_path):
    notes = tmp_path / "notes.md"
    notes.write_text("x" * (MAX_SCAN_BYTES + 1) + "\n", encoding="utf-8")

    assert content_violations([str(notes)]) == [
        f"{notes}:1: line longer than {MAX_SCAN_BYTES} bytes, not scanned"
    ]


def test_an_image_that_cannot_be_inspected_is_reported(tmp_path):
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not a png at all")

    assert content_violations([str(broken)]) == [f"{broken}: image metadata not inspectable"]


def test_the_scan_never_follows_a_symlink(tmp_path):
    email = "real.person" + "@" + "corp.example"
    secret = tmp_path / "private.txt"
    secret.write_text(f"contact {email}\n", encoding="utf-8")
    link = tmp_path / "notes.md"
    try:
        link.symlink_to(secret)
    except OSError, NotImplementedError:
        pytest.skip("this platform cannot create symlinks")

    assert content_violations([str(link)]) == [f"{link}: symbolic link not inspected"]


def stage_secret(directory):
    email = "real.person" + "@" + "corp.example"
    notes = directory / "notes.md"
    notes.write_text(f"contact {email}\n", encoding="utf-8")
    subprocess.run(["git", "add", "notes.md"], cwd=directory, check=True)  # noqa: S607
    return notes


def test_the_staged_scan_catches_content_removed_from_the_working_copy(
    tmp_path, monkeypatch, capsys
):
    git_init(tmp_path)
    stage_secret(tmp_path).unlink()
    monkeypatch.chdir(tmp_path)

    assert main(["--staged"]) == 1
    assert "notes.md:1: email address" in capsys.readouterr().out


def test_the_staged_scan_catches_an_edit_that_was_never_staged(tmp_path, monkeypatch, capsys):
    git_init(tmp_path)
    stage_secret(tmp_path).write_text("contact nobody@example.com\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert main(["--staged"]) == 1
    assert "notes.md:1: email address" in capsys.readouterr().out


def test_the_staged_scan_catches_an_unstaged_secret(tmp_path, monkeypatch, capsys):
    git_init(tmp_path)
    notes = tmp_path / "notes.md"
    notes.write_text("contact nobody@example.com\n", encoding="utf-8")
    subprocess.run(["git", "add", "notes.md"], cwd=tmp_path, check=True)  # noqa: S607
    email = "real.person" + "@" + "corp.example"
    notes.write_text(f"contact {email}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert main(["--staged"]) == 1
    assert "notes.md:1: email address" in capsys.readouterr().out


def test_the_staged_scan_reports_a_staged_symlink(tmp_path, monkeypatch, capsys):
    git_init(tmp_path)
    email = "real.person" + "@" + "corp.example"
    secret = tmp_path / "private.txt"
    secret.write_text(f"contact {email}\n", encoding="utf-8")
    link = tmp_path / "notes.md"
    try:
        link.symlink_to(secret)
    except OSError, NotImplementedError:
        pytest.skip("this platform cannot create symlinks")
    subprocess.run(["git", "add", "notes.md"], cwd=tmp_path, check=True)  # noqa: S607
    monkeypatch.chdir(tmp_path)

    assert main(["--staged"]) == 1
    output = capsys.readouterr().out
    assert "notes.md: symbolic link not inspected" in output
    assert "email address" not in output


def test_the_staged_scan_needs_a_work_tree(tmp_path, monkeypatch, capsys):
    (tmp_path / "notes.md").write_text("contact nobody@example.com\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as exit_info:
        main(["--staged"])

    assert exit_info.value.code == 1
    assert "needs a git work tree" in capsys.readouterr().err


def test_the_default_scan_needs_no_git(tmp_path, monkeypatch):
    def forbidden(*arguments, **keywords):
        raise AssertionError("the default scan must not run git")

    (tmp_path / "state.db").write_text("", encoding="utf-8")
    monkeypatch.setattr("tools.check_no_private_data.subprocess.run", forbidden)
    monkeypatch.setattr("tools.check_no_private_data.subprocess.Popen", forbidden)
    monkeypatch.chdir(tmp_path)

    assert main([]) == 1


def test_private_data_scan_flags_a_fine_grained_github_token(tmp_path):
    sample = tmp_path / "notes.md"
    token = "github" + "_pat_" + "11A" + "b" * 20 + "_" + "c" * 40
    sample.write_text(f"{token}\n", encoding="utf-8")

    assert content_violations([str(sample)]) == [f"{sample}:1: GitHub token"]


def test_the_untracked_scan_fails_clearly_outside_a_work_tree(tmp_path):
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "tools" / "check_no_private_data.py"), "--untracked"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "needs a git work tree" in result.stderr
    assert "Traceback" not in result.stderr


def test_the_untracked_scan_fails_clearly_without_git(tmp_path, monkeypatch, capsys):
    def missing_git():
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("tools.check_no_private_data.untracked_paths", missing_git)

    with pytest.raises(SystemExit) as exit_info:
        main(["--untracked"])

    assert exit_info.value.code == 1
    assert "needs git" in capsys.readouterr().err


def test_an_assigned_secret_is_read_from_the_whole_line(tmp_path):
    notes = tmp_path / "notes.md"
    assignment = "password" + ' = "' + "a" * 40 + '"'
    notes.write_text("readings " * 20000 + assignment + "\n", encoding="utf-8")

    assert content_violations([str(notes)]) == [f"{notes}:1: assigned secret"]


def test_a_stray_at_sign_on_a_huge_line_is_rejected_cheaply(tmp_path):
    notes = tmp_path / "notes.md"
    notes.write_bytes(b"x" * (MAX_SCAN_BYTES - 64) + b"@\n")

    started = time.monotonic()
    assert content_violations([str(notes)]) == []
    assert time.monotonic() - started < 5


def test_a_dangling_symlink_is_reported_instead_of_dropped(tmp_path):
    link = tmp_path / "notes.md"
    try:
        link.symlink_to(tmp_path / "gone.txt")
    except OSError, NotImplementedError:
        pytest.skip("this platform cannot create symlinks")

    assert content_violations([str(link)]) == [f"{link}: symbolic link not inspected"]


def test_the_staged_scan_reports_a_dangling_working_tree_symlink(tmp_path, monkeypatch, capsys):
    git_init(tmp_path)
    notes = tmp_path / "notes.md"
    notes.write_text("readings\n", encoding="utf-8")
    subprocess.run(["git", "add", "notes.md"], cwd=tmp_path, check=True)  # noqa: S607
    notes.unlink()
    try:
        notes.symlink_to(tmp_path / "gone.txt")
    except OSError, NotImplementedError:
        pytest.skip("this platform cannot create symlinks")
    monkeypatch.chdir(tmp_path)

    assert main(["--staged"]) == 1
    assert "notes.md: symbolic link not inspected" in capsys.readouterr().out


def test_the_staged_scan_catches_an_edit_to_a_committed_file(tmp_path, monkeypatch, capsys):
    git_init(tmp_path)
    notes = tmp_path / "notes.md"
    notes.write_text("contact nobody@example.com\n", encoding="utf-8")
    commit_all(tmp_path)
    email = "real.person" + "@" + "corp.example"
    notes.write_text(f"contact {email}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert main(["--staged"]) == 1
    assert "notes.md:1: email address" in capsys.readouterr().out


def test_the_staged_scan_keeps_the_new_path_of_a_rename(tmp_path, monkeypatch, capsys):
    git_init(tmp_path)
    notes = tmp_path / "notes.md"
    notes.write_text("contact nobody@example.com\n", encoding="utf-8")
    commit_all(tmp_path)
    subprocess.run(["git", "mv", "notes.md", "moved.md"], cwd=tmp_path, check=True)  # noqa: S607
    email = "real.person" + "@" + "corp.example"
    (tmp_path / "moved.md").write_text(f"contact {email}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert main(["--staged"]) == 1
    output = capsys.readouterr().out
    assert "moved.md:1: email address" in output
    assert "notes.md:1: email address" not in output


def test_an_address_ending_a_sentence_is_still_reported(tmp_path):
    notes = tmp_path / "notes.md"
    email = "real.person" + "@" + "corp.example"
    notes.write_text(f"Mail me at {email}.\n", encoding="utf-8")

    assert content_violations([str(notes)]) == [f"{notes}:1: email address"]


def test_an_address_followed_by_a_closing_parenthesis_is_still_reported(tmp_path):
    notes = tmp_path / "notes.md"
    email = "real.person" + "@" + "corp.example"
    notes.write_text(f"Mail me (at {email})\n", encoding="utf-8")

    assert content_violations([str(notes)]) == [f"{notes}:1: email address"]


def test_only_the_reserved_example_domains_are_exempt(tmp_path):
    notes = tmp_path / "notes.md"
    exempt = "nobody" + "@" + "example.com"
    lookalike = "someone" + "@" + "example.company"
    notes.write_text(f"{exempt}\n{lookalike}\n", encoding="utf-8")

    assert content_violations([str(notes)]) == [f"{notes}:2: email address"]


def test_a_placeholder_assignment_does_not_hide_a_real_one(tmp_path):
    notes = tmp_path / "notes.md"
    placeholder = "password" + ' = "' + "your-token-here" + '"'
    real = "password" + ' = "' + "b" * 40 + '"'
    notes.write_text(f"{placeholder} {real}\n", encoding="utf-8")

    assert content_violations([str(notes)]) == [f"{notes}:1: assigned secret"]


def test_documentation_images_are_small_and_every_named_one_exists():
    images = {path.name: path for path in (ROOT / "docs" / "images").glob("*.png")}
    assert images, "docs/images/ holds no picture"

    heavy = {
        name: path.stat().st_size
        for name, path in images.items()
        if path.stat().st_size > 300 * 1024
    }
    assert heavy == {}, f"over the 300 KB budget: {heavy}"

    named = set()
    for page in ("README.md", "docs/usage.md"):
        named |= set(re.findall(r"images/([A-Za-z0-9._-]+\.png)", read(page)))

    assert named, "no documentation page shows a picture"
    assert named - set(images) == set(), f"named but missing: {sorted(named - set(images))}"
    assert set(images) - named == set(), f"present but unused: {sorted(set(images) - named)}"


def test_the_latest_reconciliation_pins_its_actions_and_cannot_race_a_release():
    text = read(".github/workflows/promote-latest.yml")

    assert len(PINNED_ACTION.findall(text)) == text.count("uses:"), "pin every action to a SHA"
    assert "persist-credentials: false" in text
    assert "group: release-image" in text
    assert "cancel-in-progress: false" in text
    assert "queue: max" in text, "one pending slot would let a reconcile cancel a release"
    assert "workflow_dispatch:" in text
    assert "schedule:" not in text, "a timer in the shared group could cancel a release run"
