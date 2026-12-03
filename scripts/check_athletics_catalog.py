"""Compare configured iCal teams with the school's published subscriptions."""

import requests
from bs4 import BeautifulSoup

from sl_emails.ingest.athletics_ical import TEAM_IDS


def main() -> None:
    response = requests.get("https://www.kentdenver.org/cf_athletics/cms_athletic_feeds.cfm", timeout=15)
    response.raise_for_status()
    soup = BeautifulSoup(response.content, "html.parser")
    published = {int(link["data-teamid"]) for link in soup.select("a.athleticsfeed_ical_btn[data-teamid]")}
    if not published:
        raise SystemExit("The school subscription directory contained no published team IDs.")
    if published != set(TEAM_IDS):
        raise SystemExit(f"Update the athletics team list. Added {sorted(published - set(TEAM_IDS))}; removed {sorted(set(TEAM_IDS) - published)}.")
    print(f"All {len(published)} published team subscriptions are configured.")


if __name__ == "__main__":
    main()
