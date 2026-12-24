"""Build the public demo's dataset.

Separate from the management command so the gate and the generator can be
tested apart: the command's job is to refuse when the flag is absent, this
module's job is to produce a site worth looking at. Nothing here checks
DEMO_MODE -- the command does that before it calls `rebuild`, and the only
other caller is the test suite against a throwaway database.

Determinism
-----------
Every choice comes from one seeded `random.Random`, so the same seed gives
the same companies, the same names, the same leave on the same days. Two
resets a minute apart produce identical databases.

Dates are the deliberate exception: they are anchored to *today*, not to a
fixed calendar date. A fixed anchor would be more literally reproducible
and would also mean that six months from now the demo's newest attendance
row is six months old -- empty dashboards, "no records this month" on every
report, and a demo that looks broken rather than idle. Anchoring to today
keeps the shape identical and slides the window, which is the property that
actually matters to a visitor. `--anchor` pins it for tests.

Volume
------
Tuned so every screen has something on it and lists actually paginate,
while a nightly rebuild still finishes in a couple of minutes:
roughly 120 employees across 3 companies and 6 branches, with about 14
months of attendance behind them.

Signals
-------
Attendance rows go in through `bulk_create`, which does not fire
`post_save`, so the per-row leave-balance recalculation in
website/signals.py never runs -- 36,000 rows each triggering a recompute
would take hours. Leave balances are written directly instead, which is
what the recalculation would have produced.
"""
import random
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from ..demo import DEMO_ROLE_LOGINS

# ---------------------------------------------------------------------------
# Shape of the generated organisation
# ---------------------------------------------------------------------------

COMPANIES = [
    {"short_name": "ATLAS", "name": "Atlas Infratech Private Limited",
     "phone": "02041005500", "email": "people@atlasinfratech.example",
     "address": "Tower B, Magarpatta City, Hadapsar, Pune 411013"},
    {"short_name": "MERID", "name": "Meridian Logistics LLP",
     "phone": "02240887700", "email": "hr@meridianlogistics.example",
     "address": "Unit 7, Andheri East Industrial Estate, Mumbai 400069"},
    {"short_name": "NOVA", "name": "Nova Facility Services",
     "phone": "08044119900", "email": "admin@novafacility.example",
     "address": "3rd Floor, Indiranagar 100ft Road, Bengaluru 560038"},
]

BRANCHES = [
    ("Pune HQ", "Tower B, Magarpatta City, Hadapsar, Pune 411013"),
    ("Mumbai Andheri", "Unit 7, Andheri East Industrial Estate, Mumbai 400069"),
    ("Bengaluru Indiranagar", "3rd Floor, Indiranagar 100ft Road, Bengaluru 560038"),
    ("Chennai Guindy", "Plot 22, Guindy Industrial Estate, Chennai 600032"),
    ("Delhi Okhla", "C-14, Okhla Phase 2, New Delhi 110020"),
    ("Nagpur Site Office", "Wardha Road, Nagpur 440015"),
]

DEPARTMENTS = [
    "Engineering", "Operations", "Finance", "Human Resources", "Sales",
    "Customer Support", "Logistics", "Facilities", "Quality", "Procurement",
]

DESIGNATIONS = {
    "Engineering": ["Software Engineer", "Senior Engineer", "QA Engineer", "Engineering Manager"],
    "Operations": ["Operations Executive", "Shift Supervisor", "Operations Manager"],
    "Finance": ["Accounts Executive", "Finance Analyst", "Finance Manager"],
    "Human Resources": ["HR Executive", "Recruiter", "HR Manager"],
    "Sales": ["Sales Executive", "Key Account Manager", "Regional Sales Head"],
    "Customer Support": ["Support Associate", "Support Lead"],
    "Logistics": ["Dispatch Coordinator", "Fleet Supervisor", "Logistics Manager"],
    "Facilities": ["Facility Attendant", "Facility Supervisor"],
    "Quality": ["Quality Inspector", "Quality Lead"],
    "Procurement": ["Purchase Executive", "Procurement Manager"],
}

FIRST_NAMES_M = [
    "Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Sai", "Reyansh", "Krishna",
    "Ishaan", "Rohan", "Kabir", "Omkar", "Rahul", "Nikhil", "Siddharth", "Manav",
    "Yash", "Tanmay", "Harsh", "Pranav", "Kunal", "Devendra", "Ajay", "Suresh",
    "Ramesh", "Mahesh", "Prakash", "Girish", "Sandeep", "Anil",
]
FIRST_NAMES_F = [
    "Aadhya", "Diya", "Saanvi", "Ananya", "Pari", "Anika", "Navya", "Myra",
    "Sneha", "Pooja", "Kavita", "Shruti", "Megha", "Nisha", "Priya", "Radha",
    "Swati", "Trupti", "Vaishnavi", "Asha", "Neha", "Rekha", "Smita", "Jyoti",
]
LAST_NAMES = [
    "Sharma", "Patil", "Iyer", "Nair", "Mehta", "Kulkarni", "Deshmukh", "Joshi",
    "Reddy", "Chavan", "Gupta", "Shetty", "Rao", "Bhatt", "Pawar", "Verma",
    "Kadam", "Naik", "Jadhav", "Pillai", "Saxena", "Banerjee", "Das", "Khan",
]

BLOOD_GROUPS = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]
RELATIONS = ["Spouse", "Father", "Mother", "Brother", "Sister"]

LEAVE_REASONS = [
    "Family function out of town", "Not keeping well", "Medical appointment",
    "Child's school event", "Personal work", "Travelling home for a festival",
    "Recovering from fever", "House shifting", "Attending a wedding",
]
CORRECTION_REASONS = [
    "Biometric did not register on the way in",
    "Device was offline in the morning",
    "Was at the client site before office",
    "Forgot to punch out before leaving",
    "Punch recorded on the wrong device",
    "Came in through the service entrance",
]
COMPOFF_REASONS = [
    "Weekend release deployment", "Month-end stock count",
    "Client go-live support over the weekend", "Public holiday shift cover",
    "Emergency site visit on a week off", "Year-end audit support",
]
FIELD_ACTIVITIES = ["Meeting", "Site Visit", "Delivery", "Other"]
FIELD_PURPOSES = [
    "Quarterly review at client office", "Equipment inspection",
    "Handover of spares to site team", "New site survey",
    "Vendor coordination meeting", "Customer escalation visit",
]

ANNOUNCEMENTS = [
    ("Diwali holiday schedule", "normal",
     "Offices will be closed for Diwali. The holiday calendar on your dashboard "
     "shows the exact dates for your branch. Support rosters have been shared "
     "separately by each team lead."),
    ("New attendance correction window", "important",
     "Attendance corrections and comp-off claims must now be raised within 10 days "
     "of the date they relate to. After that the request has to go through HR. "
     "Please raise anything outstanding this week."),
    ("Payroll cut-off moved to the 24th", "important",
     "For this month only, the payroll cut-off is the 24th. Approve your team's "
     "leave and comp-off before then or it will land in next month's run."),
    ("Medical insurance renewal", "normal",
     "The group medical policy renews next month. Add or remove dependants from "
     "My Profile before the 20th."),
    ("Fire drill on Friday", "urgent",
     "A fire drill will run at 11:00 on Friday across all floors. Please follow "
     "your floor marshal's instructions and do not use the lifts."),
    ("Updated travel reimbursement limits", "normal",
     "Intercity travel limits have been revised. The new slabs are on the "
     "Announcements page; claims already submitted are unaffected."),
    ("Biometric device replaced at Pune HQ", "normal",
     "The main gate reader was replaced over the weekend. If your punch does not "
     "register, raise an attendance correction and Operations will confirm it."),
    ("Quarterly town hall", "normal",
     "The quarterly town hall is next Thursday at 16:00, in the Pune HQ cafeteria "
     "and on video for other branches."),
]

HOLIDAYS = [
    ("Republic Day", 1, 26, "national"),
    ("Holi", 3, 14, "national"),
    ("Gudi Padwa", 3, 30, "regional"),
    ("Good Friday", 4, 18, "regional"),
    ("Maharashtra Day", 5, 1, "regional"),
    ("Independence Day", 8, 15, "national"),
    ("Ganesh Chaturthi", 8, 27, "regional"),
    ("Gandhi Jayanti", 10, 2, "national"),
    ("Dussehra", 10, 2, "regional"),
    ("Diwali", 11, 8, "national"),
    ("Christmas", 12, 25, "national"),
]


def _png(colour):
    """A tiny solid-colour PNG, built by hand.

    Field duty selfies are a required ImageField, so a demo duty needs a
    real file behind it or the page shows a broken image. Pillow is
    available, but a handful of literal PNGs avoids spending seconds
    encoding images during a nightly rebuild and keeps the output byte-for-
    byte identical between runs, which a generated image is not guaranteed
    to be across Pillow versions.
    """
    import struct
    import zlib

    width = height = 48
    row = b"\x00" + bytes(colour) * width
    raw = row * height

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


SELFIE_BYTES = [_png(c) for c in
                ((122, 139, 160), (150, 130, 120), (120, 150, 130), (140, 140, 160))]


class DemoBuilder:
    """Wipes the business data and rebuilds it. One instance per run."""

    def __init__(self, *, seed=20260101, anchor=None, write=print):
        self.random = random.Random(seed)
        self.today = anchor or timezone.localdate()
        self.write = write
        self.counts = {}

    # -- small helpers ----------------------------------------------------

    def pick(self, items):
        return self.random.choice(list(items))

    def chance(self, probability):
        return self.random.random() < probability

    def note(self, label, count):
        self.counts[label] = count
        self.write(f"  {label:.<34} {count}")

    # -- the wipe ---------------------------------------------------------

    #: Deleted in this order, children before parents. An explicit order
    #: rather than "every model, let the cascade sort it out", because five
    #: foreign keys in this schema are on_delete=PROTECT -- HolidayCalendar
    #: .created_by, Holiday.holiday_type and .created_by, HalfDayScenario
    #: .created_by and .approved_by. Deleting Users or HolidayTypes before
    #: the rows that point at them raises ProtectedError and leaves the
    #: database half-wiped, which is the worst of the available outcomes.
    WIPE_ORDER = [
        "AuditLog", "CalendarEntry", "CelebrationWish",
        "AnnouncementRead", "Announcement",
        "PushSubscription", "PushNotificationPreference",
        "PayrollRecord", "PayrollRun",
        "AdvancePayment", "AdvanceSchedule", "AdvanceMaster",
        "SalaryHistory", "SalaryIncrement", "SalaryMaster", "SalaryUpload",
        "AttendanceCorrectionRequest",
        "BiometricPunch", "BiometricSyncRun",
        "AttendanceUpload", "EmployeeImportUpload",
        "ShiftAssignment", "Attendance",
        "HalfDayScenario", "AttendanceConfigurable",
        "LeaveBalanceHistory", "LeaveBalance", "LeaveRecord", "LeaveApplication",
        "CompOffRequestAttachment", "CompOffRequest", "CompOff",
        "LeaveCreditPolicy", "LeaveSettings",
        "MonthlyEarnedLeaves", "Holiday", "HolidayCalendar", "HolidayType",
        "FieldDuty", "AssetHandover", "Offboarding",
        "EmployeeChangeRequestFile", "EmployeeChangeRequest",
        "EmployeeAttachment", "PreviousEmploymentAttachment", "PreviousEmployment",
        "Employee", "Department", "Branch", "PayrollSettings", "Company",
    ]

    #: Kept across a wipe. The permission matrix is configuration, not
    #: business data: it is reconciled from permissions_registry.py by the
    #: seed_roles_permissions command this one calls, so deleting it here
    #: would only mean rebuilding it twice.
    WIPE_KEEP = {"Feature", "RoleFeaturePermission"}

    def wipe(self):
        from django.apps import apps

        self.write("Clearing existing business data")
        total = 0
        for name in self.WIPE_ORDER:
            model = apps.get_model("website", name)
            removed = model._base_manager.all().delete()[0]
            total += removed

        # Superusers survive. A demo instance may have one for /admin/,
        # created during deployment and not by this command -- taking it
        # away would lock the owner out of their own box every night.
        removed_users = User.objects.filter(is_superuser=False).delete()[0]
        total += removed_users

        # Anything added to the app since this list was written. A loud
        # failure now beats a demo that quietly accumulates stale rows of
        # one model for months.
        leftovers = []
        for model in apps.get_app_config("website").get_models():
            if model.__name__ in self.WIPE_KEEP:
                continue
            remaining = model._base_manager.count()
            if remaining:
                leftovers.append(f"{model.__name__} ({remaining})")
        if leftovers:
            raise RuntimeError(
                "These tables still hold rows after the wipe, which means they "
                "were added to website/models.py without being added to "
                "DemoBuilder.WIPE_ORDER: " + ", ".join(leftovers) + ". Add them "
                "to the list (children before parents) and run this again."
            )

        self.write(f"  removed {total} rows")
        return total

    # -- the build --------------------------------------------------------

    def rebuild(self):
        """Wipe, then build. One transaction: a half-seeded demo is worse
        than a wiped one, because it looks finished."""
        from ..models import Attendance
        from ..signals import suspend_leave_balance_auto_recalc

        with transaction.atomic(), suspend_leave_balance_auto_recalc():
            self.wipe()
            self.write("Building demo data")
            self.build_roles()
            self.build_companies()
            self.build_branches()
            self.build_holidays()
            self.build_employees()
            self.build_departments()
            self.build_salaries()
            self.build_attendance()
            self.build_leave()
            self.build_compoff()
            self.build_corrections()
            self.build_leave_balances()
            self.build_field_duty()
            self.build_advances()
            self.build_payroll()
            self.build_offboarding()
            self.build_shifts()
            self.build_announcements()
            # Last, deliberately. The Offboarding post_save signal calls
            # .save() on the exact Employee instance it was handed, which
            # writes every field back including user_id -- so stripping the
            # logins any earlier let a later builder resurrect a deleted
            # one and leave a dangling foreign key. Nothing creates or
            # saves an Employee after this point.
            self._remove_auto_provisioned_logins()
        return self.counts

    def build_roles(self):
        from django.core.management import call_command

        # Reconciles Groups, Features and the permission matrix from
        # permissions_registry.py. Calling the existing command rather than
        # restating the matrix means the demo can never drift from the real
        # one -- which for a demo of a permissions system is the point.
        #
        # Its output goes to a throwaway buffer: that command writes with
        # self.stdout.write directly and does not honour verbosity, so
        # without this its "Reload the Roles & Permissions page" lands in
        # the middle of this one's progress report and in the nightly
        # timer's log.
        import io as _io
        call_command("seed_roles_permissions", verbosity=0, stdout=_io.StringIO())
        # Director is granted executive_dashboard in SEED_GRANTS but is not
        # in SYSTEM_ROLES; migration 0060 creates it. Make sure it is there
        # on a database built from scratch.
        Group.objects.get_or_create(name="Director")
        self.note("roles", Group.objects.count())

    def build_companies(self):
        from ..models import Company, LeaveSettings, PayrollSettings

        self.companies = []
        for spec in COMPANIES:
            company = Company.objects.create(status="active", **spec)
            PayrollSettings.objects.create(
                company=company,
                from_date=27, to_date=26,          # a 27th-to-26th payroll cycle
                financial_year_start_month=4,
                earned_leaves_per_year=18,
                max_leave_balance=45,
                grace_period_minutes=15,
                weekend_days="sat_sun" if spec["short_name"] != "NOVA" else "sun",
                carry_forward=True,
                reset_month=4,
                request_window_days=10,
            )
            LeaveSettings.objects.create(company=company, carry_forward=True, reset_month=4)
            self.companies.append(company)
        self.note("companies", len(self.companies))

    def build_branches(self):
        from ..models import Branch

        self.branches = [Branch.objects.create(branch_name=name, branch_address=address,
                                               is_active=True)
                         for name, address in BRANCHES]
        self.note("branches", len(self.branches))

    def build_holidays(self):
        from ..models import Holiday, HolidayCalendar, HolidayType

        # Holiday rows need a User for created_by (PROTECT), and the demo
        # logins do not exist yet at this point in the build. The owning
        # account is created here and reused; it is not a login anyone can
        # use, because it has no Employee and EmployeeStatusBackend refuses
        # a user without an Active employee record.
        self.system_user = User.objects.create_user(
            username="demo-system", email="", password=None,
            first_name="Demo", last_name="System", is_active=False)

        types = {}
        for category in ("national", "regional", "company"):
            types[category] = HolidayType.objects.create(
                name=category.title(), type_category=category, is_active=True,
                color_code={"national": "#0ea5e9", "regional": "#f59e0b",
                            "company": "#10b981"}[category])

        years = sorted({self.today.year - 1, self.today.year, self.today.year + 1})

        # One calendar per branch per year, as the Holiday Calendar screen
        # expects -- but only ONE Holiday row per date in the whole system:
        # Holiday has a unique constraint on holiday_date among active rows,
        # and which branches a holiday applies to is expressed through
        # is_national and the `branches` many-to-many rather than by
        # repeating the row per branch. Seeding it per branch raises
        # IntegrityError on the second branch.
        calendars = {}
        for branch in self.branches:
            for year in years:
                calendars[(branch.pk, year)] = HolidayCalendar.objects.create(
                    branch=branch, year=year, name=f"{branch.branch_name} {year}",
                    is_active=True, created_by=self.system_user)

        holidays = 0
        for year in years:
            seen = set()
            for name, month, day, category in HOLIDAYS:
                try:
                    when = date(year, month, day)
                except ValueError:
                    continue
                # Two festivals can land on the same day (Dussehra and
                # Gandhi Jayanti both sit on 2 October in this list), and
                # the date is unique, so the first one wins.
                if when in seen:
                    continue
                seen.add(when)

                national = category == "national"
                # A regional holiday applies to some branches only, which
                # is what makes the branch-specific holiday setting worth
                # looking at. Deterministic, like everything else here.
                applies_to = (self.branches if national else
                              self.random.sample(self.branches,
                                                 self.random.randint(1, 4)))
                holiday = Holiday.objects.create(
                    holiday_calendar=calendars[(applies_to[0].pk, year)],
                    holiday_date=when, name=name,
                    holiday_type=types[category], status="declared",
                    is_national=national,
                    applies_to_all_employees=True, is_active=True,
                    created_by=self.system_user)
                holiday.branches.set(applies_to)
                holidays += 1
        calendars = len(calendars)
        self.note("holiday calendars", calendars)
        self.note("holidays", holidays)

    # -- people -----------------------------------------------------------

    HEADCOUNT = 120

    def _person_fields(self, code, first, last, gender, company, branch,
                       department, designation, joined):
        """The 50-odd columns an Employee needs, filled plausibly.

        Every field a screen displays is populated: a demo whose employee
        profiles are half blank demonstrates the opposite of what it is for.
        """
        rng = self.random
        return dict(
            employee_code=code,
            company=company, branch=branch,
            salutation="Mr." if gender == "Male" else "Ms.",
            first_name=first, last_name=last,
            middle_name=rng.choice(["", "", "", self.pick(FIRST_NAMES_M)]),
            father_name=f"{self.pick(FIRST_NAMES_M)} {last}",
            gender=gender,
            blood_group=self.pick(BLOOD_GROUPS),
            date_of_birth=date(rng.randint(1972, 2002), rng.randint(1, 12), rng.randint(1, 28)),
            place_of_birth=branch.branch_name.split()[0],
            personal_email=f"{first.lower()}.{last.lower()}{code[-3:]}@example.com",
            present_address=f"Flat {rng.randint(101, 1204)}, {self.pick(['Shanti', 'Sunrise', 'Green Acres', 'Lake View'])} Residency, {branch.branch_name.split()[0]}",
            permanent_address=f"{rng.randint(1, 240)}, {self.pick(['MG Road', 'Station Road', 'Market Lane', 'Gandhi Chowk'])}, {branch.branch_name.split()[0]}",
            personal_mobile=f"9{rng.randint(100000000, 999999999)}",
            designation=designation, department=department,
            date_of_joining=joined,
            date_of_confirmation=joined + timedelta(days=180),
            location=branch.branch_name.split()[0],
            shift_start_time=time(9, 30), shift_end_time=time(18, 30),
            is_night_shift=False,
            biometric_device_user_id=str(1000 + int(code[-3:] or 0)),
            pan_no=f"{''.join(rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ') for _ in range(5))}{rng.randint(1000, 9999)}{rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}",
            aadhar_no=str(rng.randint(100000000000, 999999999999)),
            uan_no=str(rng.randint(100000000000, 999999999999)),
            pf_no=f"PF{rng.randint(100000, 999999)}",
            esic_no=str(rng.randint(1000000000, 9999999999)),
            name_as_per_bank=f"{first} {last}",
            salary_account_number=str(rng.randint(10000000000, 99999999999)),
            ifsc_code=f"{self.pick(['HDFC', 'ICIC', 'SBIN', 'UTIB'])}0{rng.randint(100000, 999999)}",
            emergency_contact_name1=f"{self.pick(FIRST_NAMES_F)} {last}",
            emergency_contact_relation1=self.pick(RELATIONS),
            emergency_contact_mobile1=f"9{rng.randint(100000000, 999999999)}",
            force_password_change=False,
            is_fresher=False,
            use_department_defaults=True,
            status="Active",
        )

    def build_employees(self):
        from ..models import Employee

        self.employees = []
        self.logins = {}
        used_names = set()

        # The seven role logins first, so they get the low employee codes
        # and sit at the top of the directory where a visitor will find them.
        for index, entry in enumerate(DEMO_ROLE_LOGINS):
            company = self.companies[0]
            branch = self.branches[index % 3]
            department = ("Human Resources" if entry["role"] in ("HR", "Admin", "Super Admin")
                          else "Engineering" if entry["role"] in ("HOD", "Employee")
                          else "Finance")
            employee = self._create_person(
                code=entry["code"], first=entry["first_name"], last=entry["last_name"],
                gender="Male" if entry["username"] in ("superadmin", "director", "employee") else "Female",
                company=company, branch=branch, department=department,
                designation=entry["designation"],
                joined=self.today - timedelta(days=self.random.randint(700, 2200)),
                username=entry["username"], role=entry["role"],
            )
            self.logins[entry["username"]] = employee
            used_names.add((employee.first_name, employee.last_name))

        # Then the rest of the organisation.
        for n in range(len(DEMO_ROLE_LOGINS) + 1, self.HEADCOUNT + 1):
            gender = "Male" if self.chance(0.58) else "Female"
            for _ in range(40):
                first = self.pick(FIRST_NAMES_M if gender == "Male" else FIRST_NAMES_F)
                last = self.pick(LAST_NAMES)
                if (first, last) not in used_names:
                    break
            used_names.add((first, last))
            department = self.pick(DEPARTMENTS)
            self._create_person(
                code=f"DMO{n:03d}", first=first, last=last, gender=gender,
                company=self.pick(self.companies), branch=self.pick(self.branches),
                department=department, designation=self.pick(DESIGNATIONS[department]),
                joined=self.today - timedelta(days=self.random.randint(40, 2600)),
                username=None, role=None,
            )

        self.note("employees", len(self.employees))
        self.note("logins", len(self.logins))

    def _remove_auto_provisioned_logins(self):
        """Take away the accounts nobody asked for.

        The sync_user signal (website/signals.py) gives every Employee
        created without one a login of its own, with the password
        "Temp@123" -- a literal in this repository -- and
        force_password_change set. Left alone that is 113 extra accounts on
        a public demo, each with a password anyone can read off GitHub, and
        each landing its visitor on the change-password wall that the demo
        then declines: a dead end rather than a demo.

        Only the seven published logins keep an account. Employee.user is
        on_delete=SET_NULL, so removing the user leaves the employee and
        all of their attendance, leave and payroll records untouched.
        """
        from ..demo import DEMO_LOGIN_CODES
        from ..models import Employee

        stray = Employee.objects.exclude(employee_code__in=DEMO_LOGIN_CODES).exclude(user=None)
        user_ids = list(stray.values_list("user_id", flat=True))
        # force_password_change back to False as well: it is meaningless
        # without a login now, but it is what the onboarding screens read,
        # and "113 people pending a password change" is a misleading number
        # to put in front of a visitor.
        stray.update(user=None, force_password_change=False)
        User.objects.filter(pk__in=user_ids).delete()
        # The in-memory copies as well: anything that saves one of these
        # objects afterwards would otherwise write the deleted id back.
        keep = set(DEMO_LOGIN_CODES)
        for employee in self.employees:
            if employee.employee_code not in keep:
                employee.user = None
                employee.force_password_change = False
        self.note("auto-provisioned logins removed", len(user_ids))

    def _create_person(self, *, code, first, last, gender, company, branch,
                       department, designation, joined, username, role):
        from ..models import Employee

        fields = self._person_fields(code, first, last, gender, company, branch,
                                     department, designation, joined)
        user = None
        if username:
            from django.conf import settings
            user = User.objects.create_user(
                username=username, email=fields["personal_email"],
                first_name=first, last_name=last,
                password=settings.DEMO_PASSWORD)
            user.groups.add(Group.objects.get(name=role))
            # Not a Django superuser, and not staff: the brief is explicit,
            # and "Super Admin" here is a Group in this app's own role
            # system, which is a different thing entirely.
            fields["user"] = user

        employee = Employee.objects.create(**fields)
        self.employees.append(employee)
        return employee

    def build_departments(self):
        from ..models import Department

        # Reporting person and manager come from the department, which is
        # how this app expects it (Employee.use_department_defaults). The
        # HOD demo login owns Engineering so that their Team pages have a
        # real team behind them rather than an empty state.
        made = 0
        for name in DEPARTMENTS:
            members = [e for e in self.employees if e.department == name]
            if not members:
                continue
            if name == "Engineering":
                reporting = self.logins["hod"]
            else:
                seniors = [e for e in members if "Manager" in e.designation or "Head" in e.designation]
                reporting = seniors[0] if seniors else members[0]
            Department.objects.create(
                name=name, reporting_person=reporting,
                manager=self.logins["admin"],
                compoff_verifier=self.logins["hr"], is_active=True)
            made += 1
        self.note("departments", made)

    # -- compensation -----------------------------------------------------

    def build_salaries(self):
        from ..models import SalaryHistory, SalaryIncrement, SalaryMaster

        # SalaryMaster stores every component rather than deriving them, so
        # the figures are computed here the way the Create Salary Structure
        # screen would: percentages of gross, then the statutory pieces on
        # top. They only have to be internally consistent -- a payslip whose
        # components do not add up to its gross is the first thing anyone
        # looking at a payroll demo notices.
        made = increments = 0
        for employee in self.employees:
            seniority = {"Manager": 2.1, "Head": 2.8, "Lead": 1.6, "Senior": 1.5,
                         "Supervisor": 1.3, "Director": 3.4}
            multiplier = next((v for k, v in seniority.items() if k in employee.designation), 1.0)
            gross_pm = Decimal(self.random.randrange(22000, 58000, 500)) * Decimal(str(multiplier))
            gross_pm = gross_pm.quantize(Decimal("1"))
            basic = (gross_pm * Decimal("0.50")).quantize(Decimal("0.01"))
            hra = (basic * Decimal("0.40")).quantize(Decimal("0.01"))
            special = (gross_pm - basic - hra).quantize(Decimal("0.01"))
            pf_ee = (min(basic, Decimal("15000")) * Decimal("0.12")).quantize(Decimal("0.01"))
            pt = Decimal("200")
            esic_ee = ((gross_pm * Decimal("0.0075")).quantize(Decimal("0.01"))
                       if gross_pm <= Decimal("21000") else Decimal("0.00"))

            SalaryMaster.objects.create(
                employee=employee, is_active=True,
                effective_date=max(employee.date_of_joining,
                                   self.today - timedelta(days=400)),
                pf_deducted=True, esic_applicable=esic_ee > 0, gratuity_applicable=True,
                gross_ctc_pm=gross_pm, gross_ctc_pa=gross_pm * 12,
                basic_pm=basic, basic_pa=basic * 12,
                hra_pm=hra, hra_pa=hra * 12,
                sp_allowance_pm=special, sp_allowance_pa=special * 12,
                ctc_pm=gross_pm, ctc_pa=gross_pm * 12,
                pf_ee_cont_pm=pf_ee, pf_ee_cont_pa=pf_ee * 12,
                pf_er_cont_pm=pf_ee, pf_er_cont_pa=pf_ee * 12,
                esic_ee_cont_pm=esic_ee, esic_ee_cont_pa=esic_ee * 12,
                profession_tax_pm=pt, profession_tax_pa=pt * 12,
                net_salary_pm=(gross_pm - pf_ee - pt - esic_ee).quantize(Decimal("0.01")),
                net_salary_pa=((gross_pm - pf_ee - pt - esic_ee) * 12).quantize(Decimal("0.01")),
            )
            made += 1

            # A past increment for some, so Salary History and the
            # increment screens have records on both sides of today.
            if self.chance(0.35):
                effective = self.today - timedelta(days=self.random.randint(30, 500))
                old_gross = (gross_pm * Decimal("0.88")).quantize(Decimal("1"))
                SalaryIncrement.objects.create(
                    employee=employee, effective_date=effective, is_processed=True,
                    is_active=True,
                    change_set={"gross_ctc_pm": {"from": str(old_gross), "to": str(gross_pm)}})
                # SalaryHistory keeps the superseded structure, so its
                # window ends the day before the increment took effect.
                SalaryHistory.objects.create(
                    employee=employee,
                    start_date=max(employee.date_of_joining, effective - timedelta(days=365)),
                    end_date=effective - timedelta(days=1),
                    data={"gross_ctc_pm": str(old_gross),
                          "basic_pm": str((old_gross * Decimal("0.50")).quantize(Decimal("0.01"))),
                          "net_salary_pm": str((old_gross - pf_ee - pt).quantize(Decimal("0.01")))})
                increments += 1

        self.note("salary structures", made)
        self.note("salary increments", increments)

    # -- attendance -------------------------------------------------------

    ATTENDANCE_MONTHS = 14

    def build_attendance(self):
        from ..models import Attendance, Holiday

        start = self.today - timedelta(days=int(self.ATTENDANCE_MONTHS * 30.4))
        holiday_dates = set(Holiday.objects.values_list("holiday_date", flat=True))

        rows = []
        for employee in self.employees:
            day = max(start, employee.date_of_joining)
            # Everyone's own pattern, so the Late Attendance Review and
            # absence reports are not uniform: a few habitual latecomers, a
            # few with perfect records, most in between.
            lateness = self.random.choice([0.02, 0.05, 0.08, 0.15, 0.30])
            absence = self.random.choice([0.01, 0.02, 0.04, 0.08])
            while day <= self.today:
                if day.weekday() == 6 or (day.weekday() == 5 and day.day % 2 == 0):
                    rows.append(self._attendance(employee, day, "Weekend"))
                elif day in holiday_dates:
                    rows.append(self._attendance(employee, day, "Holiday"))
                else:
                    roll = self.random.random()
                    if roll < absence:
                        rows.append(self._attendance(employee, day, "Absent"))
                    elif roll < absence + 0.02:
                        rows.append(self._attendance(employee, day, "Half Day"))
                    elif roll < absence + 0.02 + lateness:
                        rows.append(self._attendance(employee, day, "Late Present"))
                    else:
                        rows.append(self._attendance(employee, day, "Present"))
                day += timedelta(days=1)

        # bulk_create skips post_save, which is the only reason this is
        # tractable: the signal in website/signals.py recomputes an
        # employee's whole leave balance on every Attendance write, and
        # there are tens of thousands of rows here. Balances are written
        # directly in build_leave_balances instead.
        Attendance.objects.bulk_create(rows, batch_size=2000)
        self.note("attendance rows", len(rows))

    def _attendance(self, employee, day, status):
        from ..models import Attendance

        rng = self.random
        if status in ("Weekend", "Holiday"):
            return Attendance(employee=employee, date=day, status=status,
                              count=Decimal("1.00") if status == "Holiday" else Decimal("0.00"),
                              is_holiday=(status == "Holiday"))
        if status == "Absent":
            return Attendance(employee=employee, date=day, status="Absent",
                              count=Decimal("0.00"), auto_absent=True)

        if status == "Late Present":
            in_time = time(9, rng.randint(46, 59)) if self.chance(0.6) else time(10, rng.randint(0, 40))
            late = 1
        else:
            in_time = time(9, rng.randint(5, 44))
            late = 0

        if status == "Half Day":
            out_time = time(13, rng.randint(30, 59))
            count = Decimal("0.50")
        else:
            out_time = time(rng.randint(18, 20), rng.randint(0, 59))
            count = Decimal("1.00")

        return Attendance(employee=employee, date=day, status=status,
                          in_time=in_time, out_time=out_time, count=count, late=late,
                          is_half_day=(status == "Half Day"))

    # -- requests ---------------------------------------------------------

    def _recent_workdays(self, employee, count, *, within_days=400):
        """Dates this employee actually attended, newest first-ish.

        Requests are hung off real attendance rows so a visitor following a
        correction request through to the attendance screen finds the day
        it refers to, rather than a date the employee was never there.
        """
        from ..models import Attendance

        earliest = self.today - timedelta(days=within_days)
        candidates = list(Attendance.objects.filter(
            employee=employee, date__gte=earliest,
        ).exclude(status__in=("Weekend", "Holiday")).values_list("date", flat=True))
        if not candidates:
            return []
        return self.random.sample(candidates, min(count, len(candidates)))

    def build_leave(self):
        from ..models import LeaveApplication

        made = 0
        statuses = ["Approved"] * 6 + ["Pending"] * 2 + ["Rejected"]
        for employee in self.employees:
            for _ in range(self.random.randint(0, 5)):
                start = self.today - timedelta(days=self.random.randint(-20, 380))
                length = self.random.choice([1, 1, 1, 2, 2, 3, 5])
                status = self.pick(statuses)
                # A handover for some, in each of its three states, so the
                # handover queue and its status column are not all one value.
                handover = None
                handover_status = "pending"
                if self.chance(0.45):
                    colleagues = [e for e in self.employees
                                  if e.department == employee.department and e.pk != employee.pk]
                    if colleagues:
                        handover = self.pick(colleagues)
                        handover_status = self.pick(["pending", "accepted", "accepted", "declined"])
                LeaveApplication.objects.create(
                    employee=employee,
                    leave_type=self.pick(["CL", "SL", "PL", "PL", "CL"]),
                    start_date=start, end_date=start + timedelta(days=length - 1),
                    is_half_day=(length == 1 and self.chance(0.15)),
                    half_day_period="first" if self.chance(0.5) else "second",
                    reason=self.pick(LEAVE_REASONS),
                    work_handover_to=handover,
                    handover_status=handover_status if handover else "pending",
                    handover_accepted_at=(timezone.now() if handover and handover_status != "pending" else None),
                    status=status,
                    rejection_reason="Team is short-staffed that week." if status == "Rejected" else "",
                )
                made += 1
        self.note("leave applications", made)

    def build_compoff(self):
        from ..models import CompOffRequest

        made = 0
        for employee in self.employees:
            if not self.chance(0.35):
                continue
            for day in self._recent_workdays(employee, self.random.randint(1, 3), within_days=300):
                status = self.pick(["Approved"] * 5 + ["Pending"] * 3 + ["Rejected"])
                verification = self.pick(["verified"] * 5 + ["pending"] * 3 + ["returned"])
                CompOffRequest.objects.create(
                    employee=employee, from_date=day, to_date=day,
                    reason=self.pick(COMPOFF_REASONS),
                    count=Decimal("1.00"), is_half_day=False, status=status,
                    verification_status=verification,
                    verified_by=self.logins["hr"].user if verification == "verified" else None,
                    verified_at=timezone.now() if verification == "verified" else None,
                    start_time=time(10, 0), end_time=time(18, 0),
                    decided_by=self.logins["admin"].user if status != "Pending" else None,
                    decided_at=timezone.now() if status != "Pending" else None,
                    rejection_reason="Not pre-approved by the reporting manager." if status == "Rejected" else "",
                )
                made += 1
        self.note("comp-off requests", made)

    def build_corrections(self):
        from ..models import Attendance, AttendanceCorrectionRequest

        made = 0
        for employee in self.employees:
            if not self.chance(0.30):
                continue
            # Inside the 10-day window for most, so a visitor signed in as
            # an employee can see live requests rather than only closed ones.
            recent = list(Attendance.objects.filter(
                employee=employee,
                date__gte=self.today - timedelta(days=9),
            ).exclude(status__in=("Weekend", "Holiday")).values_list("pk", "date", "in_time", "out_time"))
            if not recent:
                continue
            for pk, day, in_time, out_time in self.random.sample(recent, min(2, len(recent))):
                status = self.pick(["Pending"] * 4 + ["Approved"] * 4 + ["Rejected"])
                AttendanceCorrectionRequest.objects.create(
                    attendance_id=pk,
                    old_in_time=in_time, old_out_time=out_time,
                    new_in_time=time(9, 25), new_out_time=out_time or time(18, 40),
                    reason=self.pick(CORRECTION_REASONS),
                    status=status,
                    reviewed_at=timezone.now() if status != "Pending" else None,
                    rejection_reason="No supporting record from the device log." if status == "Rejected" else "",
                    approved_status="Present" if status == "Approved" else "",
                )
                made += 1
        self.note("correction requests", made)

    # -- balances, field duty, payroll ------------------------------------

    def build_leave_balances(self):
        from ..models import Attendance, LeaveBalance, PayrollSettings

        # Written directly rather than by the recalculation in
        # website/signals.py, which the bulk attendance insert deliberately
        # bypassed. The numbers are consistent with the attendance that was
        # generated, which is what the recalculation would have produced,
        # and it runs in seconds rather than hours.
        made = 0
        for employee in self.employees:
            settings_row = PayrollSettings.objects.filter(company=employee.company).first()
            period_to = self.today.replace(day=min(self.today.day, 26))
            period_from = (period_to - timedelta(days=30)).replace(day=27)
            rows = Attendance.objects.filter(
                employee=employee, date__range=(period_from, period_to))
            present = sum((row.count for row in rows), Decimal("0.00"))
            total_days = (period_to - period_from).days + 1
            late = rows.filter(late__gt=0).count()
            absent = rows.filter(status="Absent").count()
            opening = Decimal(self.random.randrange(0, 2400, 50)) / Decimal("100")
            earned = Decimal(settings_row.earned_leaves_per_year or 18) / Decimal("12")
            taken = Decimal(self.random.randrange(0, 300, 50)) / Decimal("100")
            closing = (opening + earned - taken).quantize(Decimal("0.01"))
            LeaveBalance.objects.create(
                employee=employee,
                period_from_date=period_from, period_to_date=period_to,
                opening_balance=opening, leave_taken=taken,
                number_of_days_present=present, total_number_of_days=total_days,
                late=late, leave_without_pay=Decimal(absent),
                compoff=Decimal(self.random.choice([0, 0, 0, 1, 2])),
                closing_balance=closing, leave_balance=closing,
                final_leave_balance=closing,
            )
            made += 1
        self.note("leave balances", made)

    def build_field_duty(self):
        from ..models import FieldDuty

        # Field work belongs to the roles that actually do it; seeding it
        # for Finance would make the log read as noise.
        eligible = [e for e in self.employees
                    if e.department in ("Sales", "Operations", "Logistics", "Facilities", "Engineering")]
        made = 0
        for employee in self.random.sample(eligible, min(45, len(eligible), max(1, round(len(eligible) * 0.6)))):
            # FieldDuty allows at most ONE open duty per employee
            # (one_open_field_duty_per_employee, a partial unique index on
            # employee where ended_at is null) -- which is the application's
            # rule too: you cannot start a second duty without ending the
            # first. So each person gets at most one unfinished duty, and
            # it is their most recent one.
            duties = self.random.randint(1, 5)
            open_index = duties - 1 if self.chance(0.35) else None
            for index in range(duties):
                day = self.today - timedelta(days=self.random.randint(0, 120))
                started = timezone.make_aware(datetime.combine(
                    day, time(self.random.randint(9, 11), self.random.choice([0, 15, 30, 45]))))
                # Some are left In Progress, so the log's status column and
                # its "no out time yet" handling have something to show.
                completed = index != open_index
                duty = FieldDuty(
                    employee=employee,
                    activity=self.pick(FIELD_ACTIVITIES),
                    purpose=self.pick(FIELD_PURPOSES),
                    duty_date=day, started_at=started,
                    start_latitude=Decimal(str(round(self.random.uniform(12.90, 19.20), 6))),
                    start_longitude=Decimal(str(round(self.random.uniform(72.80, 80.30), 6))),
                    start_accuracy_m=self.random.randint(5, 40),
                    status="Completed" if completed else "In Progress",
                    filled_attendance_in=True,
                    notes=self.pick(["", "", "Met the site supervisor on arrival.",
                                     "Client asked for a revised schedule."]),
                )
                if completed:
                    duty.ended_at = started + timedelta(hours=self.random.randint(2, 7))
                    duty.end_latitude = duty.start_latitude
                    duty.end_longitude = duty.start_longitude
                    duty.end_accuracy_m = self.random.randint(5, 40)
                    duty.filled_attendance_out = True
                duty.start_selfie.save(
                    f"demo-{employee.employee_code}-{day:%Y%m%d}-in.png",
                    ContentFile(self.pick(SELFIE_BYTES)), save=False)
                duty.save()
                made += 1
        self.note("field duties", made)

    def build_advances(self):
        from ..models import AdvanceMaster, AdvancePayment, AdvanceSchedule

        made = 0
        # A share of the workforce, not a fixed 34: HEADCOUNT is adjustable
        # (the tests build a small organisation), and random.sample raises
        # "Sample larger than population" the moment the fixed number
        # exceeds it. Proportional keeps every screen populated at any size.
        taking = max(1, min(len(self.employees), round(len(self.employees) * 0.28)))
        for employee in self.random.sample(self.employees, taking):
            amount = self.random.randrange(10000, 90000, 5000)
            months = self.random.choice([3, 6, 6, 10, 12])
            status = self.pick(["active"] * 5 + ["completed"] * 2 + ["awaiting_approval"] * 2 + ["rejected"])
            paid_months = (months if status == "completed"
                           else self.random.randint(0, max(0, months - 1)) if status == "active"
                           else 0)
            instalment = amount // months
            advance = AdvanceMaster.objects.create(
                employee=employee, advance_amount=amount, default_months=months,
                start_date=self.today - timedelta(days=self.random.randint(10, 400)),
                status=status,
                outstanding_amount=amount - instalment * paid_months,
            )
            # The EMI schedule, plus a payment row for each instalment
            # already recovered -- the advance detail page shows both, and
            # an advance with an outstanding figure but no schedule behind
            # it reads as a bug.
            first_month = advance.start_date.replace(day=1)
            for n in range(months):
                month = first_month
                for _ in range(n):
                    month = (month + timedelta(days=32)).replace(day=1)
                paid = n < paid_months
                AdvanceSchedule.objects.create(
                    advance=advance, due_month=month,
                    scheduled_amount=instalment,
                    paid_amount=instalment if paid else 0,
                    status=AdvanceSchedule.STATUS_PAID if paid else AdvanceSchedule.STATUS_PENDING,
                )
                if paid:
                    AdvancePayment.objects.create(
                        advance=advance, amount=instalment,
                        date=timezone.make_aware(datetime.combine(month, time(11, 0))),
                        note="Recovered with payroll")
            made += 1
        self.note("advances", made)

    def build_payroll(self):
        from ..models import PayrollRecord, PayrollRun, SalaryMaster

        runs = records = 0
        for company in self.companies:
            staff = [e for e in self.employees if e.company_id == company.pk]
            if not staff:
                continue
            for back in range(1, 5):
                anchor = (self.today.replace(day=1) - timedelta(days=1))
                for _ in range(back - 1):
                    anchor = anchor.replace(day=1) - timedelta(days=1)
                start = anchor.replace(day=27) - timedelta(days=30)
                run = PayrollRun.objects.create(
                    company=company, month=anchor.replace(day=1),
                    start_date=start, end_date=anchor.replace(day=26),
                    # The most recent run stays draft so the Payroll Run
                    # screen has one of each and the finalize action is
                    # visible rather than only its outcome.
                    status="draft" if back == 1 else "finalized",
                )
                runs += 1
                for employee in staff:
                    master = SalaryMaster.objects.filter(employee=employee, is_active=True).first()
                    if not master:
                        continue
                    lwp = Decimal(self.random.choice([0, 0, 0, 0, 1, 2]))
                    total_days = Decimal("30")
                    present = total_days - lwp
                    factor = present / total_days
                    gross = (master.gross_ctc_pm * factor).quantize(Decimal("0.01"))
                    deductions = (master.pf_ee_cont_pm + master.profession_tax_pm
                                  + master.esic_ee_cont_pm).quantize(Decimal("0.01"))
                    PayrollRecord.objects.create(
                        payroll=run, employee=employee,
                        employee_code=employee.employee_code,
                        employee_name=f"{employee.first_name} {employee.last_name}",
                        company_name=company.name, designation=employee.designation,
                        branch_name=employee.branch.branch_name if employee.branch else "",
                        date_of_joining=employee.date_of_joining,
                        month_display=anchor.strftime("%b %Y"),
                        gross_ctc=master.gross_ctc_pm,
                        opted_for_pf=True, opted_for_esic=master.esic_applicable,
                        basic_pm=master.basic_pm, hra_pm=master.hra_pm,
                        sp_allowance_pm=master.sp_allowance_pm,
                        total_gross_salary=master.gross_ctc_pm,
                        total_days=int(total_days), present_days=present,
                        leave_taken=Decimal("0.00"), leave_without_pay=lwp,
                        basic_processed=(master.basic_pm * factor).quantize(Decimal("0.01")),
                        hra_processed=(master.hra_pm * factor).quantize(Decimal("0.01")),
                        sp_allowance_processed=(master.sp_allowance_pm * factor).quantize(Decimal("0.01")),
                        gross_processed=gross,
                        pf_employee=master.pf_ee_cont_pm,
                        professional_tax=master.profession_tax_pm,
                        esic_employee=master.esic_ee_cont_pm,
                        total_deductions=deductions,
                        net_salary=(gross - deductions).quantize(Decimal("0.01")),
                        payment_date=anchor.replace(day=min(anchor.day, 28)),
                    )
                    records += 1
        self.note("payroll runs", runs)
        self.note("payroll records", records)

    # -- the rest ---------------------------------------------------------

    def build_offboarding(self):
        from ..models import AssetHandover, Employee, Offboarding

        # The Offboarding post_save signal moves the employee's status to
        # "Pending", which takes them out of every status="Active" filter.
        # So these are picked from people who carry no demo login: a
        # visitor whose own account was mid-offboarding could not sign in
        # at all, because EmployeeStatusBackend requires an Active employee.
        candidates = [e for e in self.employees
                      if e.employee_code not in {x["code"] for x in DEMO_ROLE_LOGINS}]
        made = assets = 0
        taking = max(1, min(len(candidates), round(len(candidates) * 0.08)))
        for employee in self.random.sample(candidates, taking):
            resignation = self.today - timedelta(days=self.random.randint(20, 300))
            offboarding = Offboarding.objects.create(
                employee=employee,
                date_of_resignation=resignation,
                date_of_relieving=resignation + timedelta(days=self.random.choice([30, 45, 60, 90])),
                is_active=True,
            )
            made += 1
            # AssetHandover hangs off the Offboarding, not the employee.
            for asset in self.random.sample(
                    ["Laptop", "Access card", "SIM card", "Headset", "Keys"],
                    self.random.randint(1, 3)):
                AssetHandover.objects.create(
                    offboarding=offboarding, asset_type=asset,
                    quantity=1,
                    condition_on_return=self.pick(["Good"] * 5 + ["Damaged", "Missing"]),
                    returned=self.chance(0.85),
                    remarks="Returned to Facilities",
                )
                assets += 1
        self.note("offboardings", made)
        self.note("assets handed over", assets)

    def build_shifts(self):
        from ..models import ShiftAssignment

        # Spread across past, current and future so the roster's archiving
        # (SHIFT_ROSTER_ARCHIVE_AFTER_DAYS) has rows on both sides of its cut.
        made = 0
        ops = [e for e in self.employees if e.department in ("Operations", "Logistics", "Facilities")]
        for employee in self.random.sample(ops, min(28, len(ops))):
            offset = self.random.randint(-60, 25)
            start = self.today + timedelta(days=offset)
            name, start_time, end_time, night = self.random.choice([
                ("General", time(9, 30), time(18, 30), False),
                ("Early", time(6, 0), time(14, 30), False),
                ("Afternoon", time(14, 0), time(22, 30), False),
                ("Night", time(22, 0), time(6, 30), True),
            ])
            ShiftAssignment.objects.create(
                employee=employee, shift_name=name,
                start_date=start, end_date=start + timedelta(days=self.random.choice([6, 13, 27])),
                shift_start_time=start_time, shift_end_time=end_time,
                is_night_shift=night, week_off_day=self.random.randint(0, 6),
                created_by=self.logins["admin"].user, is_active=True,
                notes="Rotating roster",
            )
            made += 1
        self.note("shift assignments", made)

    def build_announcements(self):
        from ..models import Announcement, CalendarEntry

        made = 0
        for index, (title, priority, body) in enumerate(ANNOUNCEMENTS):
            starts = self.today - timedelta(days=index * 9)
            Announcement.objects.create(
                company=self.pick(self.companies + [None]) if index % 3 == 0 else None,
                title=title, body=body, priority=priority, is_active=True,
                starts_at=timezone.make_aware(datetime.combine(starts, time(9, 0))),
                expires_at=(timezone.make_aware(datetime.combine(
                    starts + timedelta(days=45), time(18, 0))) if self.chance(0.5) else None),
                created_by=self.logins["admin"].user,
            )
            made += 1
        self.note("announcements", made)

        # A few diary entries for the role logins, so the dashboard planner
        # is not empty on the first screen a visitor lands on.
        notes = 0
        for username in ("superadmin", "admin", "hr", "hod", "employee"):
            owner = self.logins[username].user
            for offset, kind, text in (
                (0, "task", "Review pending attendance corrections"),
                (1, "task", "Approve this week's leave requests"),
                (3, "note", "Payroll cut-off is on the 26th"),
                (-2, "task", "Share the shift roster with Operations"),
            ):
                CalendarEntry.objects.create(
                    owner=owner, day=self.today + timedelta(days=offset),
                    kind=kind, text=text, completed=(offset < 0))
                notes += 1
        self.note("diary entries", notes)
