"""ABO/Rh red-cell compatibility. Lists are ordered: exact match first."""

BLOOD_GROUPS = ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"]

# recipient group -> donor groups that can give to them
CAN_RECEIVE_FROM = {
    "O-": ["O-"],
    "O+": ["O+", "O-"],
    "A-": ["A-", "O-"],
    "A+": ["A+", "A-", "O+", "O-"],
    "B-": ["B-", "O-"],
    "B+": ["B+", "B-", "O+", "O-"],
    "AB-": ["AB-", "A-", "B-", "O-"],
    "AB+": ["AB+", "AB-", "A+", "B+", "A-", "B-", "O+", "O-"],
}


def can_donate(donor_group: str, recipient_group: str) -> bool:
    return donor_group in CAN_RECEIVE_FROM[recipient_group]
