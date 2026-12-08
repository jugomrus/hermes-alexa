import asyncio

import pytest
from bs4 import BeautifulSoup

from hermes_alexa_bridge import sms_login

OTP_PAGE = '<html><title>2SV</title><form id="auth-mfa-form" action="/ap/signin" method="post">' \
           '<input name="otpCode" id="auth-mfa-otpcode"></form></html>'
SELECT_PAGE = '<html><title>Pick</title><form id="auth-select-device-form" action="/ap/send" ' \
              'method="post"><input type="radio" name="otpDeviceContext" value="aaa, TOTP">' \
              '<input type="radio" name="otpDeviceContext" value="bbb, SMS"></form></html>'


class FakeResp:
    def __init__(self, url):
        self.url = url


class FakeWrapper:
    def __init__(self, pages):
        self.pages = list(pages)
        self.sent = []

    async def session_request(self, method=None, url=None, input_data=None):
        self.sent.append(dict(input_data or {}))
        return BeautifulSoup(self.pages.pop(0) if self.pages else "<html></html>", "html.parser"), FakeResp(url)


class FakeLogin:
    def __init__(self, first_page, later_pages=()):
        self.first_page = first_page
        self._http_wrapper = FakeWrapper(later_pages)

    async def _oauth_login(self, *a, **k):
        return "https://www.amazon.es/ap/signin", BeautifulSoup(self.first_page, "html.parser")

    def _get_inputs_from_soup(self, soup):
        return {}

    def _get_request_from_soup(self, soup, url):
        return "post", url

    async def run_library_step(self, otp):
        # what _login_mode_interactive_oauth does after _oauth_login
        await self._oauth_login()
        await self._http_wrapper.session_request(input_data={"otpCode": otp, "mfaSubmit": "Submit"})


def run(coro):
    return asyncio.run(coro)


def test_code_asked_after_password_and_injected():
    login = FakeLogin(OTP_PAGE)
    asked = []

    async def ask():
        asked.append(True)
        return " 123456 "

    sms_login.install(login, ask)
    run(login.run_library_step(""))
    assert asked == [True]
    assert login._http_wrapper.sent[-1]["otpCode"] == "123456"


def test_select_device_page_picks_sms():
    login = FakeLogin(SELECT_PAGE, [OTP_PAGE])

    async def ask():
        return "654321"

    sms_login.install(login, ask)
    run(login.run_library_step(""))
    assert login._http_wrapper.sent[0]["otpDeviceContext"] == "bbb, SMS"
    assert login._http_wrapper.sent[-1]["otpCode"] == "654321"


def test_unexpected_page_raises_and_saves(tmp_path):
    login = FakeLogin("<html><title>Captcha</title></html>")

    async def ask():
        return "1"

    sms_login.install(login, ask, debug_dir=tmp_path)
    with pytest.raises(sms_login.SmsLoginUnsupported, match="Captcha"):
        run(login.run_library_step(""))
    assert (tmp_path / "login-unexpected-page.html").exists()


def test_library_still_has_the_hooked_attributes():
    from aioamazondevices.login import AmazonLogin

    for name in ("_oauth_login", "_get_inputs_from_soup", "_get_request_from_soup",
                 "_login_mode_interactive_oauth"):
        assert hasattr(AmazonLogin, name)
