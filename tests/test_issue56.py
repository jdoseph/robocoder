import pytest
from robocoder.agents.http_llm import check_url


@pytest.mark.parametrize("url", [
    "https://@api.openai.com/v1", "https://:@api.openai.com/v1", "https://api.openai.com:/v1",
    "https://u:p@api.openai.com/v1", "http://api.openai.com/v1", "https://api.openai.com:8443/v1",
    "https://evil.example/v1",
])
def test_check_url_rejects(url):
    with pytest.raises(ValueError):
        check_url(url)


@pytest.mark.parametrize("url", ["https://api.openai.com/v1", "https://api.openai.com:443/v1"])
def test_check_url_accepts(url):
    check_url(url)
