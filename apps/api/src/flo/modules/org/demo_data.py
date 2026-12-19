"""Every value the demo tenant holds, in code (E18-S09, PRIV-004): synthetic, never copied."""

ORG_NAME = "Demo Organization Co"
DEFAULT_CODE = "DEMO"
ADMIN_LOCAL = "demo.admin"

# person key, email local part, baseline roles on HQ. The first five mirror the walkthrough seed.
PEOPLE: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("requester", "demo.requester", ("project-manager",)),
    ("approver", "demo.approver", ("project-administrator", "approver", "vendor-manager")),
    ("buyer", "demo.buyer", ("sourcing-specialist", "purchasing-user")),
    ("sourcing_approver", "demo.sourcing.approver", ("sourcing-specialist",)),
    ("po_approver", "demo.po.approver", ("purchasing-user",)),
    ("viewer", "demo.viewer", ("executive-viewer",)),
)

# document type -> the person whose approval step it names
WORKFLOWS = {
    "project": "approver",
    "requisition": "approver",
    "vendor": "approver",
    "award": "sourcing_approver",
    "po": "po_approver",
}

# unit code, name, street (both kinds of address)
UNITS = (("HQ", "Headquarters", "100 Example Way"), ("PLANT", "Plant", "200 Example Park"))

DEPARTMENTS = (("OPS", "Operations"), ("ENG", "Engineering"), ("FAC", "Facilities"))
LEDGER_ACCOUNTS = (
    ("6100", "Maintenance spares"),
    ("6200", "Plant equipment"),
    ("6300", "Facility works"),
    ("6400", "IT hardware"),
)

# name, budget, unit index; Plant's stays a draft budget request (no approval, no grants there)
PROJECTS = (
    ("Line 2 modernisation", "750000.0000", 0),
    ("Cooling tower replacement", "250000.0000", 0),
    ("Warehouse racking refit", "120000.0000", 0),
    ("Office refresh", "50000.0000", 0),
    ("Boiler house upgrade", "180000.0000", 1),
)

# trading name, final vendor state
VENDORS = (
    ("Northwind Pumps", "active"),
    ("Contoso Electrical", "active"),
    ("Fabrikam Steel", "active"),
    ("Tailspin Controls", "active"),
    ("Litware Safety", "pending_approval"),
    ("Proseware Services", "suspended"),
)

# requisitions: title, project index, quantity, unit price, description of a typed line or None
# (None: the catalogue line made from the typed requisition named in CATALOGUE_FROM)
REQUISITIONS: dict[str, tuple[str, int, str, str, str | None]] = {
    "R1": ("Spare seals for line 2", 0, "10", "120.0000", None),
    "R2": ("Safety barriers", 0, "4", "850.0000", "Modular safety barrier"),
    "R3": ("Seal restock", 0, "25", "64.0000", None),
    "R4": ("Drive motors", 0, "2", "4200.0000", "Three-phase drive motor"),
    "R5": ("Cooling pump sets", 1, "6", "1500.0000", None),
    "R6": ("Racking bays", 2, "2", "6250.0000", "Heavy-duty racking bay"),
    "R7": ("Loading dock lights", 0, "3", "700.0000", "Loading dock light"),
    "R8": ("Break room furniture", 0, "5", "300.0000", "Break room table set"),
}
CATALOGUE_FROM = {"R1": "R4", "R3": "R4", "R5": "R6"}

# bids on the awarded RFQ (R5), unit price per vendor index into VENDORS
AWARDED_BIDS = (("1450.0000", 0), ("1475.0000", 1), ("1525.0000", 2))
