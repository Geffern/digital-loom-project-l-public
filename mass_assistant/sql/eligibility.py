"""Read-only fictional renewal rules shared by status and operator references."""

from datetime import date


def renewal_eligibility(record, metadata, hold_reasons):
    """Describe the current record using the stored demo clock and policy."""
    reasons = []
    if record["status"] != "active":
        reasons.append("Mock license is suspended; online renewal is blocked.")
    reasons.extend(hold_reasons)
    if record["renewal_channel"] != "online":
        reasons.append("This mock record requires an in-person appointment.")
    days = (date.fromisoformat(record["expires_on"]) - date.fromisoformat(metadata["demo_date"])).days
    if days > int(metadata["renewal_window_days"]):
        reasons.append(f"Outside the fictional {metadata['renewal_window_days']}-day renewal window.")
    if days < -int(metadata["expired_grace_days"]):
        reasons.append(f"Beyond the fictional {metadata['expired_grace_days']}-day expired-license grace period.")
    return {"eligible": not reasons, "reasons": reasons, "days_until_expiry": days}
