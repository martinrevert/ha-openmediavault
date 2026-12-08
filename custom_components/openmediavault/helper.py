"""Helper functions for OMV."""


# ---------------------------
#   format_attribute
# ---------------------------
def format_attribute(attr: str) -> str:
    res = attr.replace("-", "_")
    res = res.replace(" ", "_")
    res = res.lower()
    return res


# ---------------------------
#   format_value
# ---------------------------
def format_value(res: str) -> str:
    res = res.replace("dhcp", "DHCP")
    res = res.replace("dns", "DNS")
    res = res.replace("capsman", "CAPsMAN")
    res = res.replace("wireless", "Wireless")
    res = res.replace("restored", "Restored")
    return res
