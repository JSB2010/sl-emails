"""Ensure Cloud Monitoring checks the production automation heartbeat."""

import os
from urllib.parse import urlsplit

import google.auth
from google.auth.transport.requests import AuthorizedSession


def main() -> None:
    project = os.environ["GCP_PROJECT_ID"]
    host = urlsplit(os.environ["PUBLIC_BASE_URL"]).hostname
    if not host:
        raise SystemExit("PUBLIC_BASE_URL must have a host")
    base = f"https://monitoring.googleapis.com/v3/projects/{project}"
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    credentials = credentials.with_quota_project(project)
    with AuthorizedSession(credentials) as session:
        checks = session.get(f"{base}/uptimeCheckConfigs", timeout=15)
        checks.raise_for_status()
        display_name = "Student Leadership automation freshness"
        check = next((item for item in checks.json().get("uptimeCheckConfigs", []) if item.get("displayName") == display_name), None)
        if check is None:
            response = session.post(f"{base}/uptimeCheckConfigs", timeout=15, json={
                "displayName": display_name,
                "period": "60s",
                "timeout": "10s",
                "monitoredResource": {"type": "uptime_url", "labels": {"project_id": project, "host": host}},
                "httpCheck": {"path": "/healthz/automation", "useSsl": True, "validateSsl": True, "port": 443},
            })
            response.raise_for_status()
            check = response.json()
        policy_name = "Missed student leadership automation run"
        policies = session.get(f"{base}/alertPolicies", timeout=15)
        policies.raise_for_status()
        policy = next((item for item in policies.json().get("alertPolicies", []) if item.get("displayName") == policy_name), None)
        if policy is None:
            check_id = check["name"].rsplit("/", 1)[-1]
            response = session.post(f"{base}/alertPolicies", timeout=15, json={
                "displayName": policy_name,
                "combiner": "OR",
                "enabled": True,
                "documentation": {"mimeType": "text/markdown", "content": "The automation heartbeat is late or unreachable. Check Cloud Run logs and the Apps Script trigger history."},
                "conditions": [{
                    "displayName": "Automation heartbeat fails across locations",
                    "conditionThreshold": {
                        "filter": f'metric.type="monitoring.googleapis.com/uptime_check/check_passed" AND resource.type="uptime_url" AND metric.label.check_id="{check_id}"',
                        "comparison": "COMPARISON_LT",
                        "thresholdValue": 0.5,
                        "duration": "180s",
                        "aggregations": [{"alignmentPeriod": "60s", "perSeriesAligner": "ALIGN_FRACTION_TRUE", "crossSeriesReducer": "REDUCE_MEAN"}],
                    },
                }],
            })
            response.raise_for_status()
            policy = response.json()
        print(check["name"])
        print(policy["name"])


if __name__ == "__main__":
    main()
