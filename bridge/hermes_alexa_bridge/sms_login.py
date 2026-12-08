"""Amazon sign-in that copes with SMS codes and the 'choose how to sign in' page.

aioamazondevices 17.2.11 expects exactly: email page -> password page -> authenticator code
page, and takes the code up front. Accounts on amazon.es with a phone number and passkeys
get other pages in between (a passkey/OTP/password chooser, a 'where to send the code'
picker), and an SMS code only exists once Amazon has accepted the password.

``install`` replaces the library's ``_login_mode_interactive_oauth`` on one login object with
a small page loop that handles those pages and asks for the code when Amazon shows the code
page. It touches private attributes of ``aioamazondevices.login``; they are checked up front
and pinned by tests.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from yarl import URL

_LOGGER = logging.getLogger(__name__)

OTP_INPUT_ID = "auth-mfa-otpcode"
CVF_FORM_ID = "verification-code-form"
PASSWORD_CHOICE_FORM_ID = "sign_in_with_password_form"
SELECT_DEVICE_FORM_IDS = ("auth-select-device-form", "auth-mfa-form")
SELECT_DEVICE_RADIO = "otpDeviceContext"
MAX_PAGES = 8
_REQUIRED = ("_oauth_login", "_http_wrapper", "_create_code_verifier", "_check_login_error",
             "_extract_code_from_url", "_session_state_data", "_login_mode_interactive_oauth")

AskCode = Callable[[], Awaitable[str]]


class SmsLoginUnsupported(RuntimeError):
    """The library or the Amazon page does not look like what this flow expects."""


def _page_title(soup: Any) -> str:
    title = getattr(soup, "title", None)
    return title.get_text(strip=True) if title else "unknown"


def _form_inputs(form: Any) -> dict[str, str]:
    inputs: dict[str, str] = {}
    for field in form.find_all("input"):
        name = field.get("name")
        if not name or field.get("type") in ("submit", "button", "image"):
            continue
        if field.get("type") in ("radio", "checkbox") and not field.has_attr("checked"):
            continue
        inputs[name] = field.get("value") or ""
    return inputs


async def _submit(login: Any, base_url: Any, form: Any, extra: dict[str, str]) -> tuple[Any, Any]:
    action = form.get("action") or str(base_url)
    method = (form.get("method") or "post").upper()
    url = URL(str(base_url)).join(URL(action))
    data = _form_inputs(form)
    data.update(extra)
    soup, resp = await login._http_wrapper.session_request(method=method, url=url, input_data=data)
    return soup, resp.url


def _has_auth_code(login: Any, url: Any) -> str | None:
    try:
        return login._extract_code_from_url(URL(str(url)))
    except Exception:  # noqa: BLE001 - the library raises CannotAuthenticate when absent
        return None


def install(login: Any, ask_code: AskCode, debug_dir: Path | None = None,
            otp_code: str = "") -> None:
    """Replace ``login._login_mode_interactive_oauth`` with the page loop."""
    missing = [name for name in _REQUIRED if not hasattr(login, name)]
    if missing:
        raise SmsLoginUnsupported(
            f"aioamazondevices changed (missing {', '.join(missing)}); use an authenticator app")

    async def interactive_oauth(_otp_code: str = "") -> dict[str, Any]:
        code_verifier = login._create_code_verifier()
        url, soup = await login._oauth_login(code_verifier)
        password = login._session_state_data.login_password
        sent_password = chose_password = chose_sms = sent_code = False

        for _ in range(MAX_PAGES):
            if code := _has_auth_code(login, url):
                return {"authorization_code": code, "code_verifier": code_verifier,
                        "domain": login._session_state_data.domain}
            login._check_login_error(soup)

            pw_field = soup.find("input", {"name": "password"})
            chooser = soup.find("form", id=PASSWORD_CHOICE_FORM_ID)
            otp_field = soup.find("input", id=OTP_INPUT_ID)
            cvf_form = soup.find("form", id=CVF_FORM_ID)
            cvf_field = cvf_form.find("input", {"name": "otpCode"}) if cvf_form is not None else None
            device_form = next((f for f in (soup.find("form", id=i) for i in SELECT_DEVICE_FORM_IDS)
                                if f is not None and f.find("input", {"name": SELECT_DEVICE_RADIO})),
                               None)

            if pw_field is not None and not sent_password:
                _LOGGER.info("Sending the password")
                soup, url = await _submit(login, url, pw_field.find_parent("form"),
                                          {"password": password})
                sent_password = True
            elif chooser is not None and not chose_password:
                _LOGGER.info("Choosing 'sign in with password'")
                soup, url = await _submit(login, url, chooser, {})
                chose_password = True
            elif device_form is not None and not chose_sms:
                options = device_form.find_all("input", {"name": SELECT_DEVICE_RADIO})
                sms = [o for o in options if "sms" in (o.get("value") or "").lower()] or options
                _LOGGER.info("Asking Amazon to send the code by SMS")
                soup, url = await _submit(login, url, device_form,
                                          {SELECT_DEVICE_RADIO: sms[0].get("value") or ""})
                chose_sms = True
            elif otp_field is not None and not sent_code:
                code = otp_code.strip() or (await ask_code()).strip()
                if not code:
                    raise SmsLoginUnsupported("No code entered")
                soup, url = await _submit(login, url, otp_field.find_parent("form"),
                                          {"otpCode": code, "mfaSubmit": "Submit",
                                           "rememberDevice": "false"})
                sent_code = True
            elif cvf_field is not None and not sent_code:
                # "Verify it's you" page (/ap/cvf/approval/verifyOtp): the SMS is already sent.
                code = otp_code.strip() or (await ask_code()).strip()
                if not code:
                    raise SmsLoginUnsupported("No code entered")
                soup, url = await _submit(login, url, cvf_form,
                                          {"otpCode": code, "otpCodeHidden": code})
                sent_code = True
            else:
                break

        if code := _has_auth_code(login, url):
            return {"authorization_code": code, "code_verifier": code_verifier,
                    "domain": login._session_state_data.domain}
        login._check_login_error(soup)
        if debug_dir is not None:
            _save_debug_page(debug_dir, soup)
        raise SmsLoginUnsupported(f"Amazon showed '{_page_title(soup)}', which this login "
                                  "does not handle (captcha, app approval or another method)")

    login._login_mode_interactive_oauth = interactive_oauth
    _tolerate_landing_404(login._http_wrapper)


def _tolerate_landing_404(wrapper: Any) -> None:
    """Accept the 404 of ``/ap/maplanding`` when its URL carries the authorization code.

    The library already ignores that 404, but only when the request started at
    ``/ap/signin``. After the 'verify it's you' page the request starts at
    ``/ap/cvf/approval/verifyOtp`` and the same harmless 404 would abort the login.
    """
    original = getattr(wrapper, "_ignore_ap_signin_error", None)
    if original is None:
        return

    async def ignore(response: Any) -> bool:
        if await original(response):
            return True
        return (getattr(response, "status", None) == 404
                and "openid.oa2.authorization_code" in getattr(response.url, "query", {}))

    wrapper._ignore_ap_signin_error = ignore


def _save_debug_page(debug_dir: Path, soup: Any) -> None:
    """Keep the unexpected page (owner-only) so its forms can be checked."""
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
