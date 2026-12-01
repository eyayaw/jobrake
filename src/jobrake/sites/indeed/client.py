"""Connection settings for Indeed search and autocomplete."""

from jobrake.utils import unrake

API_URL = "https://apis.indeed.com/graphql"

# Public key from Indeed's iOS app, taken from JobSpy (https://github.com/speedyapply/JobSpy).
# The API rejects other keys with HTTP 401 or 403.
INDEED_APP_KEY = unrake(
    "b3|BPUJ?QlLQq@>8z2w}3|12aL=aF}Q5bU*Ut9wf02o11Q&Jx%MG6lC76lm=Ra{UVaz<QPR73<8MF0q0"
)

API_HEADERS = {
    "Host": "apis.indeed.com",
    "content-type": "application/json",
    "indeed-api-key": INDEED_APP_KEY,
    "accept": "application/json",
    "indeed-locale": "en-US",
    "user-agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6_1 like Mac OS X) AppleWebKit/605.1.15"
        " (KHTML, like Gecko) Mobile/15E148 Indeed App 193.1"
    ),
    "indeed-app-info": "appv=193.1; appid=com.indeed.jobsearch; osv=16.6.1; os=ios; dtype=phone",
}

# Autocomplete backs indeed.com's search box and expects browser headers.
AUTOCOMPLETE_URL = "https://autocomplete.indeed.com/api/v0/suggestions"
AUTOCOMPLETE_HEADERS = {
    "accept": "*/*",
    "accept-language": "en-US,en;q=0.9",
    "origin": "https://www.indeed.com",
    "referer": "https://www.indeed.com/",
    "user-agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
}
