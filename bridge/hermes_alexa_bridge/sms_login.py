"""Deferred one-time code for Amazon accounts whose 2-step verification uses SMS.

aioamazondevices 17.2.11 takes the OTP up front (``login_mode_interactive(otp_code)``) and
only types it in once Amazon shows the code page. That suits authenticator apps, but an SMS
code is only sent after the password is accepted. This module hooks the library's login
object so the code is asked for at the moment Amazon shows that page.

It touches private attributes of ``aioamazondevices.login`` (``_oauth_login``,
``_http_wrapper``, ``_get_inputs_from_soup``, ``_get_request_from_soup``), so it is guarded
and fails with a clear message if the library changes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

OTP_INPUT_ID = "auth-mfa-otpcode"
# Page where Amazon asks which phone (or method) should receive the code.
SELECT_DEVICE_FORM_IDS = ("auth-select-device-form", "auth-mfa-form")
SELECT_DEVICE_RADIO = "otpDeviceContext"
_REQUIRED = ("_oauth_login", "_http_wrapper", "_get_inputs_from_soup", "_get_request_from_soup")

AskCode = Callable[[], Awaitable[str]]


class SmsLoginUnsupported(RuntimeError):
    """The library or Amazon page does not look like what this hook expects."""


def _page_title(soup: Any) -> str:
    title = getattr(soup, "title", None)
    return title.get_text(strip=True) if title else "unknown"


async def _choose_sms_device(login: Any, url: Any, soup: Any) -> tuple[Any, Any]:
    """Submit the 'where should we send the code?' page with its first SMS option."""
    form = None
    for form_id in SELECT_DEVICE_FORM_IDS:
        form = soup.find("form", id=form_id)
        if form is not None and form.find("input", {"name": SELECT_DEVICE_RADIO}):
            break
        form = None
    if form is None:
        return url, soup
    options = form.find_all("input", {"name": SELECT_DEVICE_RADIO})
    sms = [o for o in options if "sms" in (o.get("value") or "").lower()] or options
    method, action = login._get_request_from_soup(soup, url)
    inputs = login._get_inputs_from_soup(soup)
    inputs[SELECT_DEVICE_RADIO] = sms[0].get("value")
    _LOGGER.info("Asking Amazon to send the code by SMS")
    new_soup, resp = await login._http_wrapper.session_request(
        method=method, url=action, input_data=inputs)
    return resp.url, new_soup


def install(login: Any, ask_code: AskCode, debug_dir: Path | None = None) -> None:
    """Hook ``login`` (an ``AmazonLogin``) so the OTP is requested when Amazon asks for it."""
    missing = [name for name in _REQUIRED if not hasattr(login, name)]
    if missing:
        raise SmsLoginUnsupported(
            f"aioamazondevices changed (missing {', '.join(missing)}); use an authenticator app")

    original_oauth_login = login._oauth_login
    wrapper = login._http_wrapper
    original_request = wrapper.session_request
    state: dict[str, str] = {}

    async def oauth_login(*args: Any, **kwargs: Any) -> tuple[Any, Any]:
        url, soup = await original_oauth_login(*args, **kwargs)
        url, soup = await _choose_sms_device(login, url, soup)
        if soup.find("input", id=OTP_INPUT_ID) is None:
            if debug_dir is not None:
                _save_debug_page(debug_dir, soup)
            raise SmsLoginUnsupported(
                f"Amazon showed '{_page_title(soup)}' instead of the code page "
                "(captcha, app approval or another method)")
        state["code"] = (await ask_code()).strip()
        if not state["code"]:
            raise SmsLoginUnsupported("No code entered")
        return url, soup

    async def session_request(*args: Any, **kwargs: Any) -> Any:
        data = kwargs.get("input_data")
        if isinstance(data, dict) and "mfaSubmit" in data and state.get("code"):
            data["otpCode"] = state["code"]
        return await original_request(*args, **kwargs)

    login._oauth_login = oauth_login
    wrapper.session_request = session_request


def _save_debug_page(debug_dir: Path, soup: Any) -> None:
    """Keep the unexpected page (owner-only) so the form ids can be checked."""
    import os

    path = debug_dir / "login-unexpected-page.html"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(soup))
        _LOGGER.info("Saved the unexpected login page to %s", path)
    except OSError:
        _LOGGER.debug("Could not save the login page", exc_info=True)


async def ask_code_from_terminal() -> str:
    """Prompt on the terminal without blocking the event loop."""
    return await asyncio.to_thread(input, "Code Amazon just sent you by SMS: ")
