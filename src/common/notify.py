import requests

from common.session import Session

DEFAULT_BARK_SERVER = "https://api.day.app"


def notify_bark(
    bark_key: str,
    title: str,
    body: str,
    *,
    server: str = DEFAULT_BARK_SERVER,
    session: requests.Session | None = None,
    **kwargs,
) -> bool:
    """通过 Bark 推送通知，额外参数（如 group, id, url, level 等）通过 kwargs 透传。"""
    if not bark_key:
        print("未提供 bark_key, 跳过 Bark 通知")
        return False

    print(f"\n准备发送 Bark 通知:\n---\n{title}\n{body}\n---")
    payload = {
        "device_key": bark_key,
        "title": title,
        "body": body,
        **{k: v for k, v in kwargs.items() if v is not None},
    }
    url = f"{server.rstrip('/')}/push"

    own_session = session is None
    client = Session(randomUA=False) if own_session else session
    try:
        resp = client.post(url, json=payload)
        if resp.status_code == 200 and resp.json().get("code") == 200:
            print("Bark 通知发送成功")
            return True
        print(f"Bark 通知发送失败, 状态码: {resp.status_code}, 响应: {resp.text}")
    except (requests.RequestException, ValueError) as err:
        print(f"Bark 通知请求异常: {err}")
    finally:
        if own_session:
            client.close()
    return False
