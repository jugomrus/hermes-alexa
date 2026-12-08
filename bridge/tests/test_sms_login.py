import asyncio

import pytest
from bs4 import BeautifulSoup
from yarl import URL

from hermes_alexa_bridge import sms_login

BASE = "https://www.amazon.es/ap/signin"
DONE = "https://www.amazon.es/ap/maplanding?openid.oa2.authorization_code=AUTH123"
CHOOSER = ('<html><title>Sign in</title><form id="signin-with-otp-form" action="/ap/signin" '
           'method="post"><input type="hidden" name="appAction" value="SIGNIN_OTP_COLLECT"></form>'
           '<form id="sign_in_with_password_form" action="/ap/signin" method="post">'
           '<input type="hidden" name="appAction" value="SIGNIN_PWD_COLLECT"></form></html>')
PASSWORD = ('<html><form name="signIn" action="/ap/signin" method="post">'
            '<input type="hidden" name="email" value="x"><input type="password" name="password">'
            '</form></html>')
SELECT = ('<html><form id="auth-select-device-form" action="/ap/send" method="post">'
          '<input type="radio" name="otpDeviceContext" value="aaa, TOTP">'
          '<input type="radio" name="otpDeviceContext" value="bbb, SMS"></form></html>')
OTP = ('<html><form id="auth-mfa-form" action="/ap/signin" method="post">'
       '<input name="otpCode" id="auth-mfa-otpcode"></form></html>')


class Resp:
    def __init__(self, url):
        self.url = URL(url)


class Wrapper:
    def __init__(self, pages):
        self.pages = list(pages)  # (html, url) returned for each request
        self.sent = []

    async def session_request(self, method=None, url=None, input_data=None):
        self.sent.append(dict(input_data or {}))
        html, next_url = self.pages.pop(0)
        return BeautifulSoup(html, "html.parser"), Resp(next_url)


class State:
    login_password = "secret"
    domain = "amazon.es"


class FakeLogin:
    def __init__(self, first_page, pages):
        self.first_page = first_page
        self._http_wrapper = Wrapper(pages)
        self._session_state_data = State()

    def _create_code_verifier(self):
        return b"verifier"

    async def _oauth_login(self, verifier):
        return URL(BASE), BeautifulSoup(self.first_page, "html.parser")

    def _check_login_error(self, soup):
        if soup.find(id="auth-error-message-box"):
            raise RuntimeError("amazon error")

    def _extract_code_from_url(self, url):
        code = url.query.get("openid.oa2.authorization_code")
        if code is None:
            raise RuntimeError("no code")
        return code

    async def _login_mode_interactive_oauth(self, otp):
        raise AssertionError("should be replaced")


def run(coro):
    return asyncio.run(coro)


def test_chooser_password_sms_code_flow():
    login = FakeLogin(CHOOSER, [(PASSWORD, BASE), (SELECT, BASE), (OTP, BASE), ("<html></html>", DONE)])
    asked = []

    async def ask():
        asked.append(1)
        return " 123456 "

    sms_login.install(login, ask)
    result = run(login._login_mode_interactive_oauth(""))
    sent = login._http_wrapper.sent
    assert sent[0]["appAction"] == "SIGNIN_PWD_COLLECT"
    assert sent[1]["password"] == "secret" and sent[1]["email"] == "x"
    assert sent[2]["otpDeviceContext"] == "bbb, SMS"
    assert sent[3]["otpCode"] == "123456"
    assert asked == [1]
    assert result == {"authorization_code": "AUTH123", "code_verifier": b"verifier",
                      "domain": "amazon.es"}


CVF = ('<html><title>Amazon</title><form id="verification-code-form" '
       'action="/ap/cvf/approval/verifyOtp" method="post">'
       '<input name="otpCode" id="input-box-otp" type="tel">'
       '<input name="otpCodeHidden" type="hidden"><input name="arb" type="hidden" value="A1">'
       '</form><form id="resend-approval-form" action="/ap/cvf/approval/resend" method="post">'
       '<input name="isResend" type="hidden" value="1"></form></html>')


def test_cvf_verification_page_after_password():
    login = FakeLogin(CHOOSER, [(PASSWORD, BASE), (CVF, BASE), ("<html></html>", DONE)])

    async def ask():
        return "424242"

    sms_login.install(login, ask)
    result = run(login._login_mode_interactive_oauth(""))
    last = login._http_wrapper.sent[-1]
    assert last["otpCode"] == "424242" and last["otpCodeHidden"] == "424242"
    assert last["arb"] == "A1" and "isResend" not in last
    assert result["authorization_code"] == "AUTH123"


def test_authenticator_code_given_up_front_is_used():
    login = FakeLogin(OTP, [("<html></html>", DONE)])

    async def ask():
        raise AssertionError("must not ask")

    sms_login.install(login, ask, otp_code="999111")
    run(login._login_mode_interactive_oauth(""))
    assert login._http_wrapper.sent[0]["otpCode"] == "999111"


def test_unexpected_page_raises_and_saves(tmp_path):
    login = FakeLogin("<html><title>Captcha</title></html>", [])

    async def ask():
        return "1"

    sms_login.install(login, ask, debug_dir=tmp_path)
    with pytest.raises(sms_login.SmsLoginUnsupported, match="Captcha"):
        run(login._login_mode_interactive_oauth(""))
    assert (tmp_path / "login-unexpected-page.html").exists()


def test_landing_404_with_code_is_tolerated():
    class R:
        def __init__(self, status, url):
            self.status, self.url = status, URL(url)

    class W:
        async def _ignore_ap_signin_error(self, response):
            return False

    w = W()
    sms_login._tolerate_landing_404(w)
    assert run(w._ignore_ap_signin_error(R(404, DONE)))
    assert not run(w._ignore_ap_signin_error(R(404, BASE)))
    assert not run(w._ignore_ap_signin_error(R(500, DONE)))


def test_library_still_has_the_hooked_attributes():
    from aioamazondevices.http_wrapper import AmazonHttpWrapper

    assert hasattr(AmazonHttpWrapper, "_ignore_ap_signin_error")
    _check_login_attrs()


def _check_login_attrs():
    from aioamazondevices.login import AmazonLogin

    for name in ("_oauth_login", "_create_code_verifier", "_check_login_error",
                 "_extract_code_from_url", "_login_mode_interactive_oauth"):
        assert hasattr(AmazonLogin, name)
