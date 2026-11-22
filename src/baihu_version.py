"""
name: "白虎面板版本"
cron: "0 0 9 * * *"
"""

import re

import requests

from common import Session, TaskContext

NAME = "白虎面板版本"
ENV_KEY = "BAIHU_VERSION"
MOCK_CONFIG = '{"current_version": "1.5.8"}'

REPO = "engigu/baihu-panel"
JSDELIVR_VERSION_URL = f"https://data.jsdelivr.com/v1/packages/gh/{REPO}/resolved"
GITHUB_RELEASE_API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"


def build_changelog_candidates(ref: str = "main") -> tuple[str, ...]:
    """生成与白虎面板 mirrors.go 一致的多源容灾候选列表。"""
    raw_url = f"https://raw.githubusercontent.com/{REPO}/{ref}/CHANGELOG.md"
    return (
        f"https://fastly.jsdelivr.net/gh/{REPO}@{ref}/CHANGELOG.md",
        f"https://cdn.jsdelivr.net/gh/{REPO}@{ref}/CHANGELOG.md",
        f"https://gcore.jsdelivr.net/gh/{REPO}@{ref}/CHANGELOG.md",
        f"https://gh-proxy.com/{raw_url}",
        f"https://ghfast.top/{raw_url}",
        f"https://ghproxy.net/{raw_url}",
        raw_url,
    )


def parse_major_minor(version: str) -> tuple[int, int] | None:
    """解析版本号前两位 (major, minor)，例如 'v1.5.8' -> (1, 5)。"""
    match = re.search(r"(\d+)\.(\d+)", str(version).strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def parse_changelog(text: str) -> tuple[str, str] | None:
    """从 CHANGELOG.md 提取最新版本号与更新摘要。"""
    lines = text.strip().splitlines()
    if not lines:
        return None

    match = re.search(r"v?(\d+\.\d+(?:\.\d+)?)", lines[0], re.IGNORECASE)
    if not match:
        return None

    version = match.group(1)
    body = "\n".join(lines[1:]).strip()
    if "\n---" in body:
        body = body.split("\n---", 1)[0].strip()
    return version, body


def fetch_from_jsdelivr(session: Session) -> tuple[str, str] | None:
    try:
        resp = session.get(JSDELIVR_VERSION_URL)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                version = str(data.get("version") or "").strip().lstrip("vV")
                if parse_major_minor(version):
                    return version, ""
    except (requests.RequestException, ValueError) as err:
        print(f"jsDelivr 版本接口请求失败: {err}")
    return None


def fetch_from_changelog(session: Session, ref: str = "main") -> tuple[str, str] | None:
    for url in build_changelog_candidates(ref):
        try:
            resp = session.get(url)
            if resp.status_code != 200:
                print(f"拉取失败 ({resp.status_code}): {url}")
                continue
            parsed = parse_changelog(resp.text)
            if parsed:
                return parsed
        except requests.RequestException as err:
            print(f"拉取异常 ({url}): {err}")
    return None


def fetch_from_github_release(session: Session) -> tuple[str, str] | None:
    try:
        resp = session.get(
            GITHUB_RELEASE_API_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                version = str(data.get("tag_name") or "").strip().lstrip("vV")
                body = str(data.get("body") or "").strip()
                if parse_major_minor(version):
                    return version, body
    except (requests.RequestException, ValueError) as err:
        print(f"GitHub Release 接口请求失败: {err}")
    return None


def fetch_latest_release(session: Session) -> tuple[str, str] | None:
    """多源容灾获取最新版本：优先 jsDelivr Tag API -> CHANGELOG 镜像矩阵 -> GitHub API。"""
    result = fetch_from_jsdelivr(session)
    if result:
        return result

    result = fetch_from_changelog(session)
    if result:
        return result

    return fetch_from_github_release(session)


def main():
    ctx = TaskContext(ENV_KEY, NAME, MOCK_CONFIG)

    current_version = str(ctx.data.get("current_version", "")).strip()
    current_mm = parse_major_minor(current_version)
    if not current_mm:
        print(f"当前版本号格式无效: {current_version!r}，请检查 {ENV_KEY} 配置")
        return

    session = Session(timeout=8, randomUA=False)
    latest = fetch_latest_release(session)
    if not latest:
        print("所有版本源均请求失败，跳过本次检查")
        return

    latest_version, release_notes = latest
    latest_mm = parse_major_minor(latest_version)
    if not latest_mm:
        print(f"无法解析最新版本号: {latest_version!r}")
        return

    if latest_mm > current_mm:
        print(f"检测到白虎面板版本更新: {current_version} -> {latest_version}")
        if not release_notes:
            changelog = fetch_from_changelog(session, ref=f"v{latest_version}")
            if changelog and changelog[0] == latest_version:
                release_notes = changelog[1]

        html_url = f"https://github.com/{REPO}/releases/tag/v{latest_version}"
        content = (
            f"白虎面板有新版本发布\n\n"
            f"当前版本: {current_version}\n"
            f"最新版本: {latest_version}\n"
            f"发布地址: {html_url}"
        )
        if release_notes:
            if len(release_notes) > 300:
                release_notes = release_notes[:300].rstrip() + "..."
            content += f"\n\n更新说明:\n{release_notes}"

        ctx.data["current_version"] = latest_version
        ctx.notify_and_save(content)
    else:
        print(f"白虎面板前两位版本无更新 (当前: {current_version}, 最新: {latest_version})")


if __name__ == "__main__":
    main()
