"""GitHub repositories a person connected, and the topologies their Terraform code describes.

One read-only download of the repository as an archive from GitHub's own download host; only .tf files are taken out of it, in
memory, and only to find resources and references (query.terraform). Nothing is written to disk, run or kept. Public repositories
only for now: a private one needs a GitHub credential, which the operator has not set up.
"""
from __future__ import annotations

import io
import re
import tarfile
import time
import urllib.error
import urllib.request

from ..query import terraform, topology

MAX_REPOSITORIES, MAX_BYTES, MAX_TF_BYTES, CACHE_SECONDS = 10, 40_000_000, 300_000, 600
MAX_DOC_BYTES, MAX_DOC_FILES = 200_000, 200
NAME, BRANCH, FOLDER = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", r"[A-Za-z0-9][A-Za-z0-9_./-]{0,99}", r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+){0,9}"
_SEEN: dict[tuple, tuple[float, list, list]] = {}


class RepositoryError(ValueError):
    """What to tell the person: the repository could not be connected or read."""


def parse(raw) -> dict:
    """owner/name, or a GitHub link, with an optional branch and folder. Anything else is refused."""
    if not isinstance(raw, dict) or set(raw) - {"repository", "branch", "folder"} or not isinstance(raw.get("repository"), str):
        raise RepositoryError("Give a GitHub repository as owner/name or as its link.")
    text = re.sub(r"^(https?://)?(www\.)?github\.com/", "", raw["repository"].strip()).removesuffix(".git").strip("/")
    m = re.fullmatch(rf"({NAME})/({NAME})(?:/tree/({BRANCH}))?", text)
    if not m or ".." in text:
        raise RepositoryError("Give a GitHub repository as owner/name or as its link.")
    branch, folder = (raw.get("branch") or m[3] or "").strip(), (raw.get("folder") or "").strip().strip("/")
    if branch and (not re.fullmatch(BRANCH, branch) or ".." in branch) or folder and (not re.fullmatch(FOLDER, folder) or ".." in folder):
        raise RepositoryError("The branch or folder has characters that are not allowed.")
    return {"owner": m[1], "name": m[2], "branch": branch, "folder": folder}


def download(repo: dict, token: str = "") -> bytes:
    """The repository as a .tar.gz from GitHub. The host is fixed; only the checked owner, name and branch go into the address."""
    url = f"https://codeload.github.com/{repo['owner']}/{repo['name']}/tar.gz/{'refs/heads/' + repo['branch'] if repo['branch'] else 'HEAD'}"
    request = urllib.request.Request(url, headers={"User-Agent": "CostLens", **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:  # noqa: S310 - https, fixed host
            data = answer.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise RepositoryError("GitHub did not give this repository. Check the name and branch. A private repository needs a GitHub connection, which is not set up yet.") from exc
        raise RepositoryError(f"GitHub answered with an error ({exc.code}). Try again in a minute.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RepositoryError("GitHub could not be reached. Try again in a minute.") from exc
    if len(data) > MAX_BYTES:
        raise RepositoryError("This repository is too large to read in one go (over 40 MB).")
    return data


def terraform_files(archive: bytes, folder: str = "") -> dict[str, str]:
    """path -> text of each .tf file, read from the archive in memory. Links and anything that is not a plain file are skipped."""
    files: dict[str, str] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                path = member.name.split("/", 1)[1] if "/" in member.name else ""  # the archive puts everything in one top folder
                if not member.isfile() or not path.endswith(".tf") or member.size > MAX_TF_BYTES or ".." in path or "/.terraform/" in "/" + path:
                    continue
                if folder and not (path.startswith(folder + "/")):
                    continue
                files[path] = tar.extractfile(member).read(MAX_TF_BYTES).decode("utf-8", "replace")
                if len(files) >= terraform.MAX_FILES:
                    break
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise RepositoryError("What GitHub sent could not be read as an archive.") from exc
    return files


def code_files(archive: bytes, folder: str = "") -> dict[str, str]:
    """path -> text of the files that can declare AWS resources: Terraform files and CloudFormation templates. Read in memory, never run."""
    files: dict[str, str] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                path = member.name.split("/", 1)[1] if "/" in member.name else ""
                if (not member.isfile() or not path.endswith((".tf", ".yaml", ".yml", ".json", ".template")) or member.size > MAX_TF_BYTES or ".." in path
                        or re.search(r"(^|/)(\.terraform|node_modules|\.git|cdk\.out)/", path) or (folder and not path.startswith(folder + "/"))):
                    continue
                text = tar.extractfile(member).read(MAX_TF_BYTES).decode("utf-8", "replace")
                if path.endswith(".tf") or ("AWS::" in text and "Resources" in text):  # other YAML and JSON is not a template
                    files[path] = text
                if len(files) >= terraform.MAX_FILES:
                    break
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise RepositoryError("What GitHub sent could not be read as an archive.") from exc
    return files


def doc_files(archive: bytes, folder: str = "") -> dict[str, str]:
    """path -> text of the files people write about the code: README and other Markdown, reStructuredText and AsciiDoc files. Read in memory."""
    files: dict[str, str] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                path = member.name.split("/", 1)[1] if "/" in member.name else ""
                if (not member.isfile() or not path.lower().endswith((".md", ".mdx", ".markdown", ".rst", ".adoc")) or member.size > MAX_DOC_BYTES or ".." in path
                        or re.search(r"(^|/)(\.terraform|node_modules|\.git|cdk\.out|vendor|dist|build)/", path) or (folder and not path.startswith(folder + "/"))):
                    continue
                files[path] = tar.extractfile(member).read(MAX_DOC_BYTES).decode("utf-8", "replace")
                if len(files) >= MAX_DOC_FILES:
                    break
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise RepositoryError("What GitHub sent could not be read as an archive.") from exc
    return files


_CODE: dict[tuple, tuple] = {}
_DOCS: dict[tuple, tuple] = {}


def docs(repos: list[dict], fetch=download, clock=time.monotonic) -> tuple[list[dict], list[str]]:
    """[{"repository", "branch", "files"}] of written documentation for every connected repository, read at most every ten minutes."""
    out, unknown = [], []
    for repo in repos[:MAX_REPOSITORIES]:
        key, label = (repo["owner"], repo["name"], repo.get("branch") or "", repo.get("folder") or ""), f"{repo['owner']}/{repo['name']}"
        hit = _DOCS.get(key)
        if hit and clock() - hit[0] < CACHE_SECONDS and fetch is download:
            out.append({"repository": label, "branch": key[2], "files": hit[1]})
            continue
        try:
            files = doc_files(fetch(repo), repo.get("folder") or "")
        except RepositoryError as exc:
            unknown.append(f"{label}: {exc}")
            continue
        if fetch is download:
            _DOCS[key] = (clock(), files)
        out.append({"repository": label, "branch": key[2], "files": files})
    return out, unknown


def code(repos: list[dict], fetch=download, clock=time.monotonic) -> tuple[list[dict], list[str]]:
    """[{"repository", "files"}] for every connected repository, read at most every ten minutes, and the repositories that could not be read."""
    out, unknown = [], []
    for repo in repos[:MAX_REPOSITORIES]:
        key, label = (repo["owner"], repo["name"], repo.get("branch") or "", repo.get("folder") or ""), f"{repo['owner']}/{repo['name']}"
        hit = _CODE.get(key)
        if hit and clock() - hit[0] < CACHE_SECONDS and fetch is download:
            out.append({"repository": label, "files": hit[1]})
            continue
        try:
            files = code_files(fetch(repo), repo.get("folder") or "")
        except RepositoryError as exc:
            unknown.append(f"{label}: {exc}")
            continue
        if fetch is download:
            _CODE[key] = (clock(), files)
        out.append({"repository": label, "files": files})
    return out, unknown


def topologies(repo: dict, fetch=download) -> list[dict]:
    """One topology per Terraform folder of the repository."""
    found = terraform.folders(terraform_files(fetch(repo), repo.get("folder") or ""))
    label = f"{repo['owner']}/{repo['name']}"
    laid = {f"{label}/{folder}" if folder else label: {"region": "", "resources": info["resources"]} for folder, info in found.items()}
    refs = {f"{label}/{folder}" if folder else label: info["refs"] for folder, info in found.items()}
    return topology.build("", {"laid": laid, "links": [], "names": {}}, refs, None, "Terraform folder")


def read(repos: list[dict], fetch=download, clock=time.monotonic) -> tuple[list[dict], list[str]]:
    """The topologies of every connected repository, read at most every ten minutes. A repository that cannot be read is named."""
    out, unknown = [], []
    for repo in repos[:MAX_REPOSITORIES]:
        key = (repo["owner"], repo["name"], repo.get("branch") or "", repo.get("folder") or "")
        hit = _SEEN.get(key)
        if hit and clock() - hit[0] < CACHE_SECONDS and fetch is download:
            found, missed = hit[1], hit[2]
        else:
            try:
                found, missed = topologies(repo, fetch), []
            except RepositoryError as exc:
                found, missed = [], [f"{repo['owner']}/{repo['name']}: {exc}"]
            if fetch is download:
                _SEEN[key] = (clock(), found, missed)
        out += [{**t, "repository": f"{repo['owner']}/{repo['name']}"} for t in found]
        unknown += missed
    return out, unknown
