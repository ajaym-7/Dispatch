import argparse
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
POLICY_FILE = ROOT / "config" / "policy.yaml"
OUTPUT_FILE = ROOT / "docs" / "policies.md"


def format_cents(cents: int) -> str:
    dollars, remainder = divmod(cents, 100)
    return f"${dollars}.{remainder:02d}"


def render_policy_markdown(policy_file: Path = POLICY_FILE) -> str:
    with policy_file.open(encoding="utf-8") as source:
        policy = yaml.safe_load(source)

    lines = [
        "# Demo-store policy reference",
        "",
        f"Policy configuration version: {policy['version']}.",
        "",
        "This document is generated from `config/policy.yaml`; edit the YAML and "
        "regenerate this file rather than changing policy text here.",
        "",
        "## Configured limits",
        "",
        f"- Standard refund window: {policy['refund']['standard_window_days']} days.",
        f"- Verified VIP refund window: {policy['refund']['vip_window_days']} days.",
        "- Automatic-approval threshold: "
        f"{format_cents(policy['refund']['auto_approval_max_cents'])}.",
        "- Final-sale categories: "
        f"{', '.join(policy['refund']['final_sale_categories'])}.",
        "- Damaged-item photo required: "
        f"{'yes' if policy['refund']['damaged_item_requires_photo'] else 'no'}.",
        "",
        "## Rules",
        "",
        "| Policy ID | Applies to | Rule |",
        "| --- | --- | --- |",
    ]
    for rule in policy["rules"]:
        description = rule["description"].replace("|", "\\|")
        lines.append(f"| `{rule['id']}` | {rule['applies_to']} | {description} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = render_policy_markdown()

    if args.check:
        if (
            not OUTPUT_FILE.exists()
            or OUTPUT_FILE.read_text(encoding="utf-8") != rendered
        ):
            raise SystemExit("docs/policies.md is out of date; regenerate it.")
        return 0

    OUTPUT_FILE.write_text(rendered, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
