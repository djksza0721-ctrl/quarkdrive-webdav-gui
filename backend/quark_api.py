"""Quark Pan API client for validating Cookies and fetching account/storage info."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import aiohttp

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36 Edg/132.0.0.0"
)

MEMBER_URL = "https://drive-pc.quark.cn/1/clouddrive/member?pr=ucpro&fr=pc"
ACCOUNT_INFO_URL = "https://pan.quark.cn/account/info?fr=pc&platform=pc"


@dataclass
class QuarkAccountStatus:
    valid: bool
    message: str = ""
    nickname: str = ""
    avatar_url: str = ""
    member_type: str = ""
    used_bytes: int = 0
    total_bytes: int = 0
    exp_at: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "message": self.message,
            "nickname": self.nickname,
            "avatar_url": self.avatar_url,
            "member_type": self.member_type,
            "used_bytes": self.used_bytes,
            "total_bytes": self.total_bytes,
            "exp_at": self.exp_at,
        }


def parse_cookie_header(cookie: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in cookie.split(";"):
        item = item.strip()
        if "=" in item:
            k, v = item.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k:
                result[k] = v
    return result


async def verify_quark_cookie(cookie: str, timeout_sec: float = 10.0) -> QuarkAccountStatus:
    cookie = (cookie or "").strip()
    if not cookie:
        return QuarkAccountStatus(valid=False, message="尚未保存 Cookie")

    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://pan.quark.cn/",
        "Origin": "https://pan.quark.cn",
        "Accept": "application/json, text/plain, */*",
        "Cookie": cookie,
    }

    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(MEMBER_URL, headers=headers, allow_redirects=False) as resp:
                if resp.status == 401:
                    return QuarkAccountStatus(valid=False, message="Cookie 已失效或未登录 (401)")
                data = await resp.json(content_type=None)
                if resp.status != 200 or data.get("status") not in (200, None) or data.get("code") not in (0, None):
                    msg = data.get("message") or f"验证失败 (HTTP {resp.status})"
                    return QuarkAccountStatus(valid=False, message=msg)

                member_data = data.get("data") or {}
                if not isinstance(member_data, dict) or "total_capacity" not in member_data:
                    return QuarkAccountStatus(valid=False, message="账户信息不完整，请稍后重试")
                used_bytes = int(member_data.get("use_capacity") or 0)
                total_bytes = int(member_data.get("total_capacity") or 0)
                member_type = str(member_data.get("member_type") or "NORMAL")
                exp_at = int(member_data.get("exp_at") or 0)

            nickname = ""
            avatar_url = ""
            try:
                async with session.get(ACCOUNT_INFO_URL, headers=headers, allow_redirects=False) as acc_resp:
                    if acc_resp.status == 200:
                        acc_json = await acc_resp.json(content_type=None)
                        acc_data = acc_json.get("data") or {}
                        nickname = str(acc_data.get("nickname") or "")
                        avatar_url = str(acc_data.get("avatarUri") or "")
            except Exception:
                pass

            return QuarkAccountStatus(
                valid=True,
                message="Cookie 有效",
                nickname=nickname or "夸克用户",
                avatar_url=avatar_url,
                member_type=member_type,
                used_bytes=used_bytes,
                total_bytes=total_bytes,
                exp_at=exp_at,
            )
    except aiohttp.ClientError as exc:
        return QuarkAccountStatus(valid=False, message=f"网络请求失败: {exc}")
    except Exception as exc:
        return QuarkAccountStatus(valid=False, message=f"校验异常: {exc}")
