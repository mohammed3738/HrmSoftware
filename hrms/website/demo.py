"""What the public demo instance contains, as inert data.

Imported by the demo context processor (to list the logins on the sign-in
page), by the seeder (to create them), and by the tests (to check the two
agree). Deliberately holds no model imports, matching
permissions_registry.py, so it is safe to import from anywhere including a
migration.

Nothing here is secret. The password is printed on the sign-in page on
purpose: a demo a visitor has to ask for credentials to is a demo nobody
looks at. It only ever applies to an instance whose .env sets DEMO_MODE,
whose database is generated, and which is wiped nightly.
"""

#: Nine employees out of the seeded set get a login, one per role, plus two
#: ordinary staff. Order is most-privileged first, which is also the order
#: the sign-in page lists them in -- a visitor who tries exactly one will
#: try the first, and the first should be the one that shows the most.
#:
#: `role` must name a Group. Six come from permissions_registry.SYSTEM_ROLES;
#: "Director" is created by migration 0060_executive_dashboard and is the
#: only role that can open the Executive summary besides Super Admin, so it
#: gets a login or that page goes unseen.
DEMO_ROLE_LOGINS = [
    {
        "username": "superadmin",
        "role": "Super Admin",
        "code": "DMO001",
        "first_name": "Aarav",
        "last_name": "Sharma",
        "designation": "Head of People Operations",
        "shows": "Everything: settings, roles and permissions, payroll, audit log.",
    },
    {
        "username": "admin",
        "role": "Admin",
        "code": "DMO002",
        "first_name": "Diya",
        "last_name": "Nair",
        "designation": "HR Operations Manager",
        "shows": "Company-wide records, approvals and corrections, without role editing.",
    },
    {
        "username": "director",
        "role": "Director",
        "code": "DMO003",
        "first_name": "Vikram",
        "last_name": "Rao",
        "designation": "Managing Director",
        "shows": "The Executive summary -- headcount, cost and attrition at a glance.",
    },
    {
        "username": "payroll",
        "role": "Payroll Officer",
        "code": "DMO004",
        "first_name": "Neha",
        "last_name": "Kulkarni",
        "designation": "Payroll Officer",
        "shows": "Salary structures, payroll runs, advances and salary slips.",
    },
    {
        "username": "hr",
        "role": "HR",
        "code": "DMO005",
        "first_name": "Rohan",
        "last_name": "Patil",
        "designation": "HR Executive",
        "shows": "Onboarding, employee records and leave -- but not payroll or roles.",
    },
    {
        "username": "hod",
        "role": "HOD",
        "code": "DMO006",
        "first_name": "Sneha",
        "last_name": "Iyer",
        "designation": "Engineering Manager",
        "shows": "One team: their attendance, leave approvals and field duty.",
    },
    {
        "username": "employee",
        "role": "Employee",
        "code": "DMO007",
        "first_name": "Kabir",
        "last_name": "Mehta",
        "designation": "Senior Engineer",
        "shows": "Self-service: own attendance, payslips, leave and comp-off.",
    },
]

#: The seeded employee codes that carry a login, for the seeder to special-case.
DEMO_LOGIN_CODES = tuple(entry["code"] for entry in DEMO_ROLE_LOGINS)
