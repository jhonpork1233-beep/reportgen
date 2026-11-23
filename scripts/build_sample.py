"""Build the built-in template's sample data from real public sources.

    uv run python scripts/build_sample.py

Facts come from NVD (description, CVSS, affected versions, references), the CISA Known
Exploited Vulnerabilities catalog (confirmed exploitation) and FIRST EPSS (exploit
probability). Verdicts come from the transparent rules in verdict() below, which the
report's methodology section repeats word for word. Nothing is invented.
"""

from __future__ import annotations

import json
import statistics
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

OUT = Path("src/reportgen/templates/cve-report/examples/findings.json")
CVES = [
    "CVE-2024-3400",
    "CVE-2025-53770",
    "CVE-2025-0282",
    "CVE-2024-21762",
    "CVE-2023-4966",
    "CVE-2023-34362",
    "CVE-2023-20198",
    "CVE-2024-47575",
    "CVE-2024-4577",
    "CVE-2023-22515",
    "CVE-2024-23897",
    "CVE-2021-44228",
    "CVE-2024-3094",
    "CVE-2024-6387",
    "CVE-2023-48795",
    "CVE-2023-38546",
]
UA = "reportgen-sample-builder"
NVD = "https://services.nvd.nist.gov/rest/json/cves/2.0?cveId={}"
KEV = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
EPSS = "https://api.first.org/data/v1/epss?cve={}"
VENDORS = {
    "paloaltonetworks": "Palo Alto Networks",
    "fortinet": "Fortinet",
    "citrix": "Citrix",
    "openbsd": "OpenBSD",
    "tukaani": "Tukaani",
    "progress": "Progress",
    "jenkins": "Jenkins",
    "cisco": "Cisco",
    "atlassian": "Atlassian",
    "apache": "Apache",
    "php": "PHP",
    "ivanti": "Ivanti",
    "microsoft": "Microsoft",
    "haxx": "curl",
    "openssh": "OpenSSH",
}
PRODUCTS = {
    "pan-os": "PAN-OS",
    "fortios": "FortiOS",
    "fortiproxy": "FortiProxy",
    "fortimanager": "FortiManager",
    "netscaler_application_delivery_controller": "NetScaler ADC",
    "netscaler_gateway": "NetScaler Gateway",
    "moveit_transfer": "MOVEit Transfer",
    "ios_xe": "IOS XE",
    "confluence_data_center": "Confluence Data Center",
    "confluence_server": "Confluence Server",
    "log4j": "Log4j",
    "xz": "XZ Utils",
    "openssh": "OpenSSH",
    "libcurl": "libcurl",
    "connect_secure": "Connect Secure",
    "policy_secure": "Policy Secure",
    "neurons_for_zero-trust_access": "Neurons for ZTA",
    "sharepoint_server": "SharePoint Server",
    "jenkins": "Jenkins",
    "php": "PHP",
}
SEVERITY_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3, "None": 4}
# KEV entries carry an official name; these widely used names cover CVEs outside KEV.
TITLES = {
    "CVE-2024-6387": "OpenSSH regreSSHion: Signal Handler Race Condition in sshd",
    "CVE-2024-3094": "XZ Utils Backdoor in liblzma 5.6.0 and 5.6.1",
    "CVE-2023-48795": "Terrapin Attack: SSH Transport Prefix Truncation",
    "CVE-2023-38546": "libcurl Cookie Injection With None File",
}


def fetch_json(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.loads(response.read())
        except Exception as exc:  # noqa: BLE001 - retry any network hiccup
            print(f"  retry {attempt + 1} for {url[:80]}: {exc}")
            time.sleep(8 * (attempt + 1))
    raise SystemExit(f"giving up on {url}")


def pick_cvss(metrics: dict[str, Any]) -> dict[str, Any] | None:
    for key, version in (
        ("cvssMetricV31", "3.1"),
        ("cvssMetricV40", "4.0"),
        ("cvssMetricV30", "3.0"),
    ):
        entries = metrics.get(key) or []
        entries = sorted(entries, key=lambda e: e.get("type") != "Primary")
        if entries:
            data = entries[0]["cvssData"]
            return {
                "score": float(data["baseScore"]),
                "version": version,
                "vector": data["vectorString"],
                "severity": data["baseSeverity"].title(),
            }
    return None


def nice(name: str, table: dict[str, str]) -> str:
    return table.get(name, name.replace("_", " ").title())


def epss_score_text(score: float) -> str:
    """Three decimals, but never round a probability below 1 up to 1.000."""
    return "above 0.999" if score >= 0.9995 else f"{score:.3f}"


def epss_rank_text(percentile: float) -> str:
    if percentile >= 0.999:
        return "in the top 0.1% of all scored CVEs"
    return f"higher than {percentile:.1%} of all scored CVEs"


def affected_rows(cve: dict[str, Any]) -> list[dict[str, str]]:
    """Version ranges first; exact versions of one product folded into a single row."""
    ranged = affected_ranges(cve)
    exact: dict[tuple[str, str], list[str]] = {}
    for config in cve.get("configurations", []):
        for node in config.get("nodes", []):
            for match in node.get("cpeMatch", []):
                parts = match["criteria"].split(":")
                if match.get("vulnerable") and parts[5] not in {"*", "-"}:
                    key = (nice(parts[3], VENDORS), nice(parts[4], PRODUCTS))
                    if parts[5] not in exact.setdefault(key, []):
                        exact[key].append(parts[5])
    for (vendor, product), versions in exact.items():
        shown = (
            ", ".join(versions)
            if len(versions) <= 6
            else f"{versions[0]} to {versions[-1]} ({len(versions)} releases)"
        )
        ranged.append({"vendor": vendor, "product": product, "versions": shown})
    return ranged[:8]


def affected_ranges(cve: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    seen: set[tuple[str, ...]] = set()
    for config in cve.get("configurations", []):
        for node in config.get("nodes", []):
            for match in node.get("cpeMatch", []):
                if not match.get("vulnerable"):
                    continue
                parts = match["criteria"].split(":")
                vendor, product, version = parts[3], parts[4], parts[5]
                if version not in {"*", "-"}:
                    continue  # exact versions are folded together by affected_rows
                start = match.get("versionStartIncluding") or match.get("versionStartExcluding")
                end_ex, end_in = match.get("versionEndExcluding"), match.get("versionEndIncluding")
                if start and end_ex:
                    versions = f"{start} to before {end_ex}"
                elif end_ex:
                    versions = f"before {end_ex}"
                elif start and end_in:
                    versions = f"{start} to {end_in}"
                elif end_in:
                    versions = f"up to {end_in}"
                else:
                    versions = "all versions"
                row = {
                    "vendor": nice(vendor, VENDORS),
                    "product": nice(product, PRODUCTS),
                    "versions": versions,
                }
                if end_ex:
                    row["fixed_in"] = end_ex
                key = tuple(row.values())
                if key not in seen:
                    seen.add(key)
                    rows.append(row)
    return rows


def verdict(
    cvss: dict[str, Any], epss: dict[str, Any] | None, kev: dict[str, Any] | None
) -> tuple[str, str, str]:
    """(verdict, confidence, reasoning). The same rules are printed in the report."""
    score = epss["score"] if epss else 0.0
    pct = epss["percentile"] if epss else 0.0
    vector = cvss.get("vector", "")
    network = "AV:N" in vector
    no_privs = "PR:N" in vector
    epss_text = (
        f"Its EPSS score is {epss_score_text(score)}, {epss_rank_text(pct)}."
        if epss
        else "No EPSS score is published yet."
    )
    if kev:
        ransom = (
            " CISA lists it as used in ransomware campaigns."
            if kev.get("ransomware") == "Known"
            else ""
        )
        return (
            "Actively exploited",
            "High",
            f"CISA added this CVE to the Known Exploited Vulnerabilities catalog on "
            f"{kev['date_added']}, which requires reliable evidence of exploitation in the "
            f"wild.{ransom} {epss_text}",
        )
    if score >= 0.1 or (network and no_privs and cvss["score"] >= 9.0):
        return (
            "Likely exploitable",
            "Medium",
            f"It is not in the KEV catalog, but it is reachable over the network"
            f"{' without credentials' if no_privs else ''} with a CVSS score of "
            f"{cvss['score']}. {epss_text}",
        )
    if network and cvss["score"] >= 4.0:
        return (
            "Exploitable under conditions",
            "Medium",
            f"It is not in the KEV catalog and exploitation needs specific conditions "
            f"described in the CVSS vector ({vector}). {epss_text}",
        )
    return (
        "Unlikely",
        "Low",
        f"It is not in the KEV catalog, needs local access or unusual conditions, and "
        f"{epss_text[0].lower() + epss_text[1:]}",
    )


def main() -> None:
    print("KEV catalog...")
    kev_all = {v["cveID"]: v for v in fetch_json(KEV)["vulnerabilities"]}
    print("EPSS scores...")
    epss_all = {e["cve"]: e for e in fetch_json(EPSS.format(",".join(CVES)))["data"]}
    findings: list[dict[str, Any]] = []
    for number, cve_id in enumerate(CVES, start=1):
        print(f"NVD {number}/{len(CVES)} {cve_id}")
        cve = fetch_json(NVD.format(cve_id))["vulnerabilities"][0]["cve"]
        time.sleep(6.5)  # NVD allows 5 requests per 30 seconds without an API key
        cvss = pick_cvss(cve.get("metrics", {}))
        if cvss is None:
            print("  skipped: no CVSS score yet")
            continue
        description = next(d["value"] for d in cve["descriptions"] if d["lang"] == "en")
        k = kev_all.get(cve_id)
        kev = None
        if k:
            kev = {
                "listed": True,
                "date_added": k["dateAdded"],
                "due_date": k["dueDate"],
                "ransomware": "Known"
                if k.get("knownRansomwareCampaignUse") == "Known"
                else "Unknown",
            }
        e = epss_all.get(cve_id)
        epss = (
            {
                "score": round(float(e["epss"]), 5),
                "percentile": round(float(e["percentile"]), 5),
                "date": e["date"],
            }
            if e
            else None
        )
        label, confidence, reasoning = verdict(cvss, epss, kev)
        refs = [r for r in cve.get("references", []) if r["url"].startswith("https://")]
        tags = {t for r in refs for t in r.get("tags", [])}
        evidence = [
            {
                "source": "NVD",
                "url": f"https://nvd.nist.gov/vuln/detail/{cve_id}",
                "note": f"CVSS {cvss['version']} base score {cvss['score']}",
            }
        ]
        if kev:
            evidence.insert(
                0,
                {
                    "source": "CISA KEV catalog",
                    "url": "https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
                    "note": f"Added {kev['date_added']}, federal remediation due {kev['due_date']}",
                },
            )
        if epss:
            evidence.append(
                {
                    "source": "FIRST EPSS",
                    "url": f"https://api.first.org/data/v1/epss?cve={cve_id}",
                    "note": f"Score {epss_score_text(epss['score'])} on {epss['date']}",
                }
            )
        evidence += [
            {"source": "Exploit reference", "url": r["url"]}
            for r in refs
            if "Exploit" in r.get("tags", [])
        ][:2]
        steps = [
            "Find every asset running an affected version from the table above.",
            "Upgrade to the fixed release named in the vendor advisory.",
        ]
        if kev:
            steps.append("CISA's required action: " + k["requiredAction"].strip().rstrip(".") + ".")
        steps.append(
            "Until patched, restrict network access to the affected service and watch "
            "its logs for exploitation attempts."
        )
        finding: dict[str, Any] = {
            "id": cve_id,
            "title": (
                k["vulnerabilityName"] if k else TITLES.get(cve_id, description.split(". ")[0])
            )[:160],
            "severity": cvss["severity"],
            "cvss": {"score": cvss["score"], "version": cvss["version"], "vector": cvss["vector"]},
            "published": cve["published"][:10],
            "description": description,
            "exploitability": {
                "verdict": label,
                "confidence": confidence,
                "reasoning": reasoning,
                "evidence": evidence,
            },
            "affected": affected_rows(cve),
            "remediation": {
                "status": "Patch available"
                if tags & {"Patch", "Vendor Advisory", "Release Notes"}
                else "No fix yet",
                "summary": "Apply the vendor's fixed release; the steps below are ordered by "
                "urgency.",
                "steps": steps,
            },
            "references": [
                {
                    "title": ", ".join(r.get("tags", [])) or r.get("source", "Reference"),
                    "url": r["url"],
                }
                for r in refs[:6]
            ],
        }
        cwes = sorted(
            {
                d["value"]
                for w in cve.get("weaknesses", [])
                for d in w["description"]
                if d["value"].startswith("CWE-")
            }
        )
        if cwes:
            finding["cwe"] = cwes
        if epss:
            finding["epss"] = epss
        if kev:
            finding["kev"] = kev
        findings.append(finding)

    def priority(f: dict[str, Any]) -> float:
        return (
            (100 if "kev" in f else 0)
            + 50 * f.get("epss", {}).get("score", 0)
            + 2 * f["cvss"]["score"]
        )

    findings.sort(key=priority, reverse=True)
    for rank, finding in enumerate(findings, start=1):
        finding["rank"] = rank
    now = datetime.now(UTC).replace(microsecond=0)
    kev_count = sum("kev" in f for f in findings)
    ransom = sum(f.get("kev", {}).get("ransomware") == "Known" for f in findings)
    counts = {s: sum(f["severity"] == s for f in findings) for s in SEVERITY_ORDER}
    median_epss = statistics.median(f.get("epss", {}).get("score", 0) for f in findings)
    report = {
        "title": "Vulnerability Intelligence Report",
        "subtitle": f"Exploitability assessment of {len(findings)} high-impact CVEs",
        "id": f"VIR-{now:%Y-%m%d}",
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "prepared_by": "Adwaith Anand",
        "prepared_for": "Security operations",
        "tlp": "TLP:CLEAR",
        "keywords": ["CVE", "exploitability", "KEV", "EPSS", "CVSS"],
        "summary": [
            f"This report assesses {len(findings)} high-impact vulnerabilities and gives a clear "
            f"verdict on whether each can realistically be exploited today. {kev_count} are "
            f"listed in CISA's Known Exploited Vulnerabilities catalog, which means exploitation "
            f"in the wild has been confirmed, and {ransom} of those are known to have been used in "
            f"ransomware campaigns.",
            f"{counts['Critical']} are rated Critical and {counts['High']} High by their CVSS base "
            f"score. The median EPSS score across the set is {epss_score_text(median_epss)}, "
            f"so the typical finding here is far more likely to be exploited than an average "
            f"CVE.",
            "Each finding below gives its verdict and the evidence behind it, the affected "
            "product versions with the fixed release where one exists, and the ordered steps "
            f"to remediate. Data was collected from NVD, the CISA KEV catalog and FIRST EPSS on "
            f"{now:%d %B %Y}.",
        ],
        "methodology": [
            "Facts come from three public sources: the National Vulnerability Database for "
            "descriptions, CVSS scores, affected versions and references; the CISA Known "
            "Exploited Vulnerabilities catalog for confirmed exploitation; and FIRST's Exploit "
            "Prediction Scoring System for the probability of exploitation in the next 30 days.",
            "Verdicts follow fixed rules. A CVE in the KEV catalog is Actively exploited, with "
            "high confidence. Otherwise it is Likely exploitable when its EPSS score is at least "
            "0.10, or when it is reachable over the network without credentials and scores 9.0 "
            "or more. Otherwise a network-reachable CVE scoring 4.0 or more is Exploitable under "
            "conditions. Everything else is Unlikely.",
            "Findings are ordered by priority: KEV listing first, then EPSS, then CVSS score.",
        ],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps({"report": report, "findings": findings}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT} with {len(findings)} findings")


if __name__ == "__main__":
    main()
