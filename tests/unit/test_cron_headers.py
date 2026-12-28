from infra.cron import FX_USER_AGENT, fx_request_headers


def test_fx_request_headers_adds_user_agent():
    headers = fx_request_headers({"Authorization": "Bearer x"})
    assert headers["user-agent"] == FX_USER_AGENT
    assert headers["Authorization"] == "Bearer x"


def test_fx_request_headers_does_not_mutate_input():
    headers = {"Authorization": "Bearer x"}
    fx_request_headers(headers)
    assert headers == {"Authorization": "Bearer x"}
