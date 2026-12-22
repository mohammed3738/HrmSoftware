import os
from django.db import models
from django.utils.timezone import now
import datetime
from django.core.validators import MinValueValidator, MaxValueValidator
from .utils.dates import day_in_month
from datetime import date, timedelta
from django.conf import settings
import datetime
from dateutil.relativedelta import relativedelta
from django.utils import timezone
from django.db.models import JSONField  # for PostgreSQL
from decimal import Decimal
from django.contrib.auth.models import User, Group

# Create your models here.
# Stored value -> label. The rest of the app filters on the lowercase values.
status = {
    'active': 'Active',
    'inactive': 'Inactive',
}
class Company(models.Model):
    short_name = models.CharField(max_length=10, unique=True, verbose_name="Short Name")  # ZC, UI, etc.
    name = models.CharField(max_length=100, verbose_name="Company Name")  # Full company name
    phone = models.CharField(max_length=15, verbose_name="Phone Number")  # Contact phone number
    email = models.EmailField(verbose_name="Email")  # Contact email
    address = models.TextField(verbose_name="Company Address")  # Full address
    tan_number = models.CharField(max_length=20, blank=True, null=True, verbose_name="TAN Number")  # TAN No
    pan_number = models.CharField(max_length=20, blank=True, null=True, verbose_name="PAN Number")  # PAN No
    employer_pf = models.CharField(max_length=20, blank=True, null=True, verbose_name="Employer PF Number")  # Employer PF
    ptrc_number = models.CharField(max_length=20, blank=True, null=True, verbose_name="PTRC Number")  # PTRC
    ptec_number = models.CharField(max_length=20, blank=True, null=True, verbose_name="PTEC Number")  # PTEC
    esic_number = models.CharField(max_length=20, blank=True, null=True, verbose_name="ESIC Number")  # ESIC No
    logo = models.ImageField(upload_to="company_logos/", blank=True, null=True, verbose_name="Logo")
    status = models.CharField(max_length=50, choices=status, default='active')
    def __str__(self):
        return f"{self.short_name} - {self.name}"


class Branch(models.Model):
    branch_name= models.CharField(max_length=100)
    branch_address = models.TextField(verbose_name="Branch Address", blank=True, null=True,)  # Full address
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return f"{self.branch_name}"


class Department(models.Model):
    """A department plus who signs off for it: a reporting person who
    handles day-to-day approvals, and a manager above them. Employees
    normally inherit both from their department (Employee.
    use_department_defaults), but can be pointed at a different reporting
    person individually -- e.g. most of Sales reports to one person while a
    few report to someone else.

    Deliberately NOT company-scoped, matching Branch (the other
    org-structure lookup in this app), and named rather than FK'd from
    Employee.department: that field is a free-text CharField holding years
    of existing values, and turning it into a foreign key would rewrite
    every employee fixture and template in the project for no gain here.
    Employees are linked to a department by name (case-insensitively)."""
    name = models.CharField(max_length=100, verbose_name="Department Name")
    reporting_person = models.ForeignKey(
        "Employee", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="departments_as_reporting_person",
        help_text="Handles approvals for this department day to day.",
    )
    manager = models.ForeignKey(
        "Employee", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="departments_as_manager",
        help_text="Approves above the reporting person. May be the same person.",
    )
    compoff_verifier = models.ForeignKey(
        "Employee", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="departments_to_verify",
        help_text="Verifies comp-off work before an approver can decide the request.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            # Conditioned on is_active so an archived department doesn't
            # permanently block re-creating one with the same name.
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(is_active=True),
                name="unique_active_department_name",
            ),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.sync_employees()

    def sync_employees(self):
        """Push this department's reporting person/manager onto every
        employee who follows the department default. Without this, changing
        who signs off for a department would only affect employees added
        afterwards."""
        from django.db.models.functions import Lower

        if not self.is_active:
            return
        (
            Employee.objects
            .annotate(dept_lower=Lower("department"))
            .filter(dept_lower=self.name.lower(), use_department_defaults=True)
            .update(reporting_person=self.reporting_person, manager=self.manager)
        )
        # The reporting person/manager is usually a member of the department
        # they sign off for, and the bulk update above would have just made
        # them their own approver. Employee.save() guards against that, but
        # .update() bypasses it, so undo it here.
        for approver_id in {self.reporting_person_id, self.manager_id} - {None}:
            Employee.objects.filter(pk=approver_id, reporting_person_id=approver_id).update(reporting_person=None)
            Employee.objects.filter(pk=approver_id, manager_id=approver_id).update(manager=None)


BLOOD_GROUP_CHOICES = [
    ("A+", "A+"),
    ("A-", "A-"),
    ("B+", "B+"),
    ("B-", "B-"),
    ("AB+", "AB+"),
    ("AB-", "AB-"),
    ("O+", "O+"),
    ("O-", "O-"),
    ("Others", "Others"),
]

SALUTATION_CHOICES = [
    ("Mr.", "Mr."),
    ("Mrs.", "Mrs."),
    ("Ms.", "Ms."),
    ("Dr.", "Dr."),
    ("Prof.", "Prof."),
]


def employee_photo_path(instance, filename):
    # Random name: media files are served publicly, so the URL must not be
    # guessable from the employee code.
    import os
    import uuid
    ext = os.path.splitext(filename)[1].lower() or ".jpg"
    return f"employees/photos/{uuid.uuid4().hex}{ext}"


class Employee(models.Model):

    user = models.OneToOneField(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="employee_profile"
    )
    force_password_change = models.BooleanField(default=True)

    # Personal Details
    company = models.ForeignKey("Company",null=True, blank=True, on_delete=models.CASCADE)
    branch = models.ForeignKey("Branch",null=True, blank=True, on_delete=models.CASCADE)
    salutation = models.CharField(max_length=10, choices=SALUTATION_CHOICES, null=True, blank=True, verbose_name="Salutation")
    first_name = models.CharField(max_length=100, null=True, blank=True, verbose_name="First Name")
    middle_name = models.CharField(max_length=100, null=True, blank=True, verbose_name="Middle Name")
    last_name = models.CharField(max_length=100, null=True, blank=True, verbose_name="Last Name")
    father_name = models.CharField(max_length=100, null=True, blank=True, verbose_name="Father's Name")
    gender = models.CharField(max_length=15, choices=[("Male", "Male"), ("Female", "Female")], null=True, blank=True, verbose_name="Gender")
    blood_group = models.CharField(max_length=10, null=True, blank=True, verbose_name="Blood Group", choices=BLOOD_GROUP_CHOICES)
    date_of_birth = models.DateField(null=True, blank=True, verbose_name="Date of Birth")
    place_of_birth = models.CharField(max_length=255, null=True, blank=True, verbose_name="Place of Birth")
    personal_email = models.EmailField(null=True, blank=True, verbose_name="Personal Email ID")
    present_address = models.TextField(null=True, blank=True, verbose_name="Present Address")
    permanent_address = models.TextField(null=True, blank=True, verbose_name="Permanent Address")
    personal_mobile = models.CharField(max_length=30, null=True, blank=True, verbose_name="Personal Mobile No")
    date_of_marriage = models.DateField(blank=True, null=True, verbose_name="Date of Marriage")
    photo = models.ImageField(upload_to=employee_photo_path, null=True, blank=True, verbose_name="Photo")

    # Onboarding: the day the record was started (HR may edit directly for
    # ONBOARDING_EDIT_DAYS after it, until onboarding is 100%), and whether
    # the employee is a fresher (no previous employment to fill in).
    onboarding_started_at = models.DateField(default=date.today, null=True, blank=True, verbose_name="Onboarding started")
    is_fresher = models.BooleanField(default=False, verbose_name="Fresher (no previous employment)")

    # ZCPL Office Details
    employee_code = models.CharField(max_length=50, unique=True, null=True, blank=True, verbose_name="Employee Code")
    designation = models.CharField(max_length=100, null=True, blank=True, verbose_name="Designation")
    department = models.CharField(max_length=100, null=True, blank=True, verbose_name="Department")

    # ── Reporting line ────────────────────────────────────────────────
    # Who may approve this employee's leave / comp-off / attendance
    # correction requests, on top of Admin/HR. Normally inherited from the
    # employee's Department, but overridable per employee (see
    # use_department_defaults) because departments are not uniform: most of
    # Sales may report to one person while a handful report to another.
    use_department_defaults = models.BooleanField(
        default=True,
        verbose_name="Use department's reporting person & manager",
        help_text="When on, this employee follows whoever is set on their department.",
    )
    reporting_person = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="reportees", verbose_name="Reporting Person",
    )
    manager = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="team_members", verbose_name="Manager",
    )
    date_of_joining = models.DateField(null=True, blank=True, verbose_name="Date of Joining")
    date_of_confirmation = models.DateField(blank=True, null=True, verbose_name="Date of Confirmation")
    location = models.CharField(max_length=255, null=True, blank=True, verbose_name="Location")
    shift_start_time = models.TimeField(
        null=True,
        blank=True,
        verbose_name="Shift Start Time"
    )
    shift_end_time = models.TimeField(
        null=True,
        blank=True,
        verbose_name="Shift End Time"
    )
    WEEKDAY_CHOICES = [
        (0, 'Monday'), (1, 'Tuesday'), (2, 'Wednesday'), (3, 'Thursday'),
        (4, 'Friday'), (5, 'Saturday'), (6, 'Sunday'),
    ]
    # Comma-separated weekday numbers (Monday 0 ... Sunday 6), e.g. "5,6"
    # for Saturday + Sunday or "4,5" for Friday + Saturday. Blank = follow
    # the company's weekend rule. Read it through week_off_weekdays.
    week_off_days = models.CharField(
        max_length=20, blank=True, default="",
        verbose_name="Weekly Off Days",
        help_text="Overrides the company's default weekly off -- one or more days "
                   "(e.g. Saturday and Sunday, or Friday and Saturday). Leave blank to "
                   "use the company default.",
    )

    @property
    def week_off_weekdays(self):
        """This employee's own weekly off days as a frozenset of weekday
        numbers, or None to follow the company rule."""
        return parse_week_off_days(self.week_off_days)

    def get_week_off_days_display(self):
        return describe_week_off_days(self.week_off_days)

    # ── Biometric (eSSL / eTimeTrackLite) attendance sync ─────────────
    # The punch device identifies people by its own user id, which is only
    # sometimes the same string as employee_code. The sync matches on the
    # eSSL employee code first and falls back to this, so it only needs
    # filling in for the employees whose two codes differ.
    is_night_shift = models.BooleanField(
        default=False,
        verbose_name="Night shift employee",
        help_text="Duty runs across midnight, so a day's in-time is that day's LAST "
                   "punch and its out-time the NEXT day's first punch. A Shift Roster "
                   "entry whose timings cross midnight overrides this for those dates.",
    )
    biometric_device_user_id = models.CharField(
        max_length=50, null=True, blank=True,
        verbose_name="Biometric device user ID",
        help_text="Only needed when the punch machine's user ID differs from the "
                   "employee code. Leave blank to match on employee code.",
    )

    # Statutory Details
    pan_no = models.CharField(max_length=30, null=True, blank=True, verbose_name="PAN No")
    aadhar_no = models.CharField(max_length=30, null=True, blank=True, verbose_name="Aadhar No")
    voter_id = models.CharField(max_length=30, null=True, blank=True, verbose_name="Voter ID")
    passport = models.CharField(max_length=30, null=True, blank=True, verbose_name="Passport")
    uan_no = models.CharField(max_length=30, null=True, blank=True, verbose_name="Universal Account No. (UAN)")
    pf_no = models.CharField(max_length=30, null=True, blank=True, verbose_name="PF No")
    esic_no = models.CharField(max_length=30, null=True, blank=True, verbose_name="ESIC No")

    # Banking Details
    name_as_per_bank = models.CharField(max_length=100, null=True, blank=True, verbose_name="Name As Per Bank Record")
    salary_account_number = models.CharField(max_length=30, null=True, blank=True, verbose_name="Salary Account Number")
    ifsc_code = models.CharField(max_length=30, null=True, blank=True, verbose_name="IFSC Code")
    # assets
    # assets = models.ManyToManyField('Asset', related_name='assigned_employees',null=True, blank=True, verbose_name="Assigned Assets")

    # Emergency Contact Details
    emergency_contact_name1 = models.CharField(max_length=100, null=True, blank=True, verbose_name="Emergency Contact Name 1")
    emergency_contact_relation1 = models.CharField(
        max_length=50,
        choices=[("Spouse", "Spouse"), ("Father", "Father"), ("Mother", "Mother"),
                 ("Brother", "Brother"), ("Sister", "Sister"), ("Son", "Son"),
                 ("Daughter", "Daughter"), ("Other", "Other")],
        null=True, blank=True,
        verbose_name="Emergency Contact Relation 1"
    )
    emergency_contact_mobile1 = models.CharField(max_length=30, null=True, blank=True, verbose_name="Emergency Contact Mobile No 1")
    emergency_contact_name2 = models.CharField(max_length=100, null=True, blank=True, verbose_name="Emergency Contact Name 2")
    emergency_contact_relation2 = models.CharField(
        max_length=50,
        choices=[("Spouse", "Spouse"), ("Father", "Father"), ("Mother", "Mother"),
                 ("Brother", "Brother"), ("Sister", "Sister"), ("Son", "Son"),
                 ("Daughter", "Daughter"), ("Other", "Other")],
        null=True, blank=True,
        verbose_name="Emergency Contact Relation 2"
    )
    emergency_contact_mobile2 = models.CharField(max_length=30, null=True, blank=True, verbose_name="Emergency Contact Mobile No 2")
    status = models.CharField(max_length=50, choices=[("Active", "Active"), ("Pending", "Pending"), ("Left", "Left"), ("Archived", "Archived")] , default='Active')

    def get_department_record(self):
        """The Department row matching this employee's department name, or
        None (the name may be legacy free text with no department defined)."""
        if not self.department:
            return None
        return Department.objects.filter(
            name__iexact=self.department.strip(), is_active=True
        ).first()

    def apply_reporting_defaults(self):
        """Copy the department's reporting person/manager onto this employee
        when they follow the department default. Copied rather than resolved
        on read so 'whose requests can I approve' stays a plain indexed FK
        lookup instead of a per-employee department join."""
        if not self.use_department_defaults:
            return
        department = self.get_department_record()
        if department is None:
            return
        self.reporting_person = department.reporting_person
        self.manager = department.manager

    def save(self, *args, **kwargs):
        self.apply_reporting_defaults()
        # Nobody approves their own requests. This can happen legitimately --
        # the reporting person of a department is themselves a member of it --
        # so it is silently cleared rather than raised as a validation error.
        if self.pk:
            if self.reporting_person_id == self.pk:
                self.reporting_person = None
            if self.manager_id == self.pk:
                self.manager = None
        super().save(*args, **kwargs)

    def get_approvers(self):
        """Employees who may approve this employee's requests, on top of
        Admin/HR. Reporting person and manager are often the same person."""
        return [p for p in (self.reporting_person, self.manager) if p is not None]

    def __str__(self):
        return f"{self.first_name} {self.last_name}"


class PreviousEmployment(models.Model):
    employee = models.ForeignKey(Employee, related_name="previous_employments", on_delete=models.CASCADE)
    employer_name = models.CharField(max_length=100, verbose_name="Employer Name")
    from_date = models.DateField(verbose_name="From")
    to_date = models.DateField(verbose_name="To")
    last_ctc = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Last CTC p.a")

    def __str__(self):
        return f"{self.employer_name} ({self.employee})"


class PreviousEmploymentAttachment(models.Model):
    previous_employment = models.ForeignKey(
        PreviousEmployment,
        related_name="documents",
        on_delete=models.CASCADE
    )
    file = models.FileField(upload_to="previous_employment_docs/")
    document_name = models.CharField(max_length=255, blank=True, null=True)

    def __str__(self):
        return f"{self.document_name or 'Document'} - {self.previous_employment.employer_name}"

    @property
    def filename(self):
        return os.path.basename(self.file.name) if self.file else ""


class EmployeeAttachment(models.Model):
    employee = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="attachments"
    )
    file = models.FileField(upload_to="employee_attachments/")
    FILE_NAME_CHOICES = [
        ('aadhaar', 'Aadhaar'),
        ('pan', 'PAN'),
        ('resume', 'Resume'),
        ('offer_letter', 'Offer Letter'),
        ('other', 'Other'),

        # add more
    ]
    other_file_name = models.CharField(
        max_length=255,
        null=True,
        blank=True
    )

    file_name = models.CharField(max_length=50, choices=FILE_NAME_CHOICES, blank=True, null=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def get_display_name(self):
        if self.file_name == "other" and self.other_file_name:
            return self.other_file_name
        return dict(self.FILE_NAME_CHOICES).get(self.file_name, "Document")

    @property
    def filename(self):
        return os.path.basename(self.file.name) if self.file else ""

    def __str__(self):
        return f"{self.get_display_name()} - {self.employee}"

 
#     def __str__(self):
#         return f"{self.asset_name} ({self.assigned_to})"


class EmployeeChangeRequest(models.Model):
    """Edits to an employee record that need approval before they apply:
    someone without the employee_change_approval permission (HR) editing
    an employee whose onboarding is complete, or whose onboarding started
    more than ONBOARDING_EDIT_DAYS ago. Nothing changes on the employee
    until an approver approves; see website/services/employee_changes.py."""

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [(STATUS_PENDING, "Pending"), (STATUS_APPROVED, "Approved"), (STATUS_REJECTED, "Rejected")]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="change_requests")
    requested_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    requested_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)

    # {field: {"label", "old", "new", "raw"}} -- old/new for display, raw to apply.
    field_changes = models.JSONField(default=dict, blank=True)
    photo = models.ImageField(upload_to="employee_change_requests/", null=True, blank=True)
    clear_photo = models.BooleanField(default=False)
    # {"create": [{"key", "data", "label"}], "update": [{"id", "data", "old", "label"}], "delete": [{"id", "label"}]}
    previous_employment = models.JSONField(default=dict, blank=True)
    # [{"id", "label"}] -- existing KYC documents to remove (new ones are EmployeeChangeRequestFile rows).
    documents_to_delete = models.JSONField(default=list, blank=True)

    decided_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-requested_at"]

    def __str__(self):
        return f"Change request for {self.employee} ({self.get_status_display()})"


class EmployeeChangeRequestFile(models.Model):
    """A file uploaded as part of a pending EmployeeChangeRequest: a new KYC
    document, or a document for a previous-employment row."""

    KIND_KYC = "kyc"
    KIND_PREVIOUS_EMPLOYMENT = "prev_emp"

    request = models.ForeignKey(EmployeeChangeRequest, on_delete=models.CASCADE, related_name="files")
    kind = models.CharField(max_length=10, choices=[(KIND_KYC, "KYC document"), (KIND_PREVIOUS_EMPLOYMENT, "Previous employment document")])
    file = models.FileField(upload_to="employee_change_requests/")
    # KYC: document type, or the EmployeeAttachment it replaces.
    file_name = models.CharField(max_length=50, blank=True, null=True)
    other_file_name = models.CharField(max_length=255, blank=True, null=True)
    replaces_attachment_id = models.PositiveIntegerField(null=True, blank=True)
    # Previous employment: "id:<pk>" for an existing row, "new:<n>" for one being added.
    prev_key = models.CharField(max_length=30, blank=True, null=True)
    document_name = models.CharField(max_length=255, blank=True, null=True)


class Offboarding(models.Model):
    employee = models.ForeignKey(Employee, related_name="offboarding", on_delete=models.CASCADE)
    date_of_resignation = models.DateField(verbose_name="Date of Resignation")
    date_of_relieving = models.DateField(verbose_name="Date of Relieving")
    experience_certificate = models.FileField(upload_to="offboarding/certificates/", verbose_name="Experience Certificate", blank=True , null=True)
    relieving_letter = models.FileField(upload_to="offboarding/relieving_letters/", verbose_name="Relieving Letter", blank=True , null=True)
    other_documents = models.FileField(upload_to="offboarding/other_documents/", blank=True, null=True, verbose_name="Other Documents")
    fnf_documents = models.FileField(upload_to="offboarding/fnf/", blank=True, null=True, verbose_name="FNF Document")
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"Offboarding for {self.employee}"


# New model for Asset handover
class AssetHandover(models.Model):
    CONDITION_CHOICES = [
        ('Good', 'Good'),
        ('Damaged', 'Damaged'),
        ('Missing', 'Missing'),
    ]

    offboarding = models.ForeignKey(Offboarding, related_name="asset_handovers", on_delete=models.CASCADE)
    asset_type = models.CharField(max_length=100, verbose_name="Asset Type")
    quantity = models.PositiveIntegerField(default=1, verbose_name="Quantity")
    condition_on_return = models.CharField(max_length=20, choices=CONDITION_CHOICES, default='Good', verbose_name="Condition on Return")
    remarks = models.TextField(blank=True, null=True, verbose_name="Remarks")
    asset_photo = models.FileField(upload_to="offboarding/asset_photos/", blank=True, null=True, verbose_name="Asset Photo")
    receipt = models.FileField(upload_to="offboarding/asset_receipts/", blank=True, null=True, verbose_name="Receipt / Proof")
    returned = models.BooleanField(default=True, verbose_name="Returned?")  # checkbox

    def __str__(self):
        return f"{self.asset_type} x{self.quantity} ({self.offboarding})"


    # employee_status = models.CharField(
    #     max_length=10,
    #     choices=[("Active", "Active"), ("Left", "Left")],
    #     default="Left",
    #     verbose_name="Employee Status"
    # )


class SalaryMaster(models.Model):
    # Dropdowns
    employee = models.ForeignKey(Employee,null=True,blank=True,on_delete=models.CASCADE)
    is_active = models.BooleanField(default=True,null=True, blank=True)  # To flag current active salary
    effective_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)

    pf_deducted = models.BooleanField(default=False,null=True, blank=True, verbose_name="PF Deducted/Not Deducted")
    gratuity_applicable = models.BooleanField(default=False,null=True, blank=True, verbose_name="Gratuity Applicable")
    esic_applicable = models.BooleanField(default=False,null=True, blank=True, verbose_name="ESIC Applicable")

    # Salary Components (Monthly and Annually)
    gross_ctc_pm = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Gross CTC (P.M)")
    gross_ctc_pa = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Gross CTC (P.A)")
    basic_pm = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Basic (P.M)")
    basic_pa = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Basic (P.A)")
    hra_pm = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="HRA (P.M)")
    hra_pa = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="HRA (P.A)")
    sp_allowance_pm = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Special Allowance (P.M)")
    sp_allowance_pa = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Special Allowance (P.A)")
    allowance1_pm = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Allowance 1 (P.M)")
    allowance1_pa = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Allowance 1 (P.A)")
    allowance2_pm = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Allowance 2 (P.M)")
    allowance2_pa = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Allowance 2 (P.A)")
    stat_bonus_pm = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Stat Bonus (P.M)")
    stat_bonus_pa = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Stat Bonus (P.A)")

    # Guaranteed Cash
    guaranteed_cash_pm = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Guaranteed Cash (P.M)")
    guaranteed_cash_pa = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Guaranteed Cash (P.A)")
    gratuity_pm = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Gratuity (P.M)")
    gratuity_pa = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Gratuity (P.A)")

    # Cost to Company
    ctc_pm = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Cost to Company (P.M)")
    ctc_pa = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Cost to Company (P.A)")

    # Deductions
    pf_er_cont_pm = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="PF (Employer Contribution P.M)")
    pf_er_cont_pa = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="PF (Employer Contribution P.A)")
    esic_er_cont_pm = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="ESIC (Employer Contribution P.M)")
    esic_er_cont_pa = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="ESIC (Employer Contribution P.A)")
    pf_ee_cont_pm = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="PF (Employee Contribution P.M)")
    pf_ee_cont_pa = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="PF (Employee Contribution P.A)")
    esic_ee_cont_pm = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="ESIC (Employee Contribution P.M)")
    esic_ee_cont_pa = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="ESIC (Employee Contribution P.A)")
    # Profession Tax
    profession_tax_pm = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True,    verbose_name="Profession Tax (P.M)")
    profession_tax_pa = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True,    verbose_name="Profession Tax (P.A)")

    # Net Salary
    net_salary_pm = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Net Salary (P.M)")
    net_salary_pa = models.DecimalField(max_digits=10, decimal_places=2,null=True, blank=True, verbose_name="Net Salary (P.A)")
    def __str__(self):
        return f"Offboarding for {self.employee} - {self.gross_ctc_pm}"




# atul

class LeaveApplication(models.Model):
    LEAVE_TYPES = [
        ("CL", "Casual Leave"),
        ("SL", "Sick Leave"),
        ("PL", "Paid Leave"),
        ("COFF", "Comp-Off Adjustment"),
        ("LWP", "Leave Without Pay"),
    ]

    employee = models.ForeignKey("Employee", on_delete=models.CASCADE)
    # No longer asked on the apply form; kept for older applications.
    leave_type = models.CharField(max_length=10, choices=LEAVE_TYPES, blank=True, default="")
    start_date = models.DateField()
    end_date = models.DateField()
    is_half_day = models.BooleanField(default=False)
    HALF_DAY_PERIODS = [("first", "First half"), ("second", "Second half")]
    half_day_period = models.CharField(max_length=10, choices=HALF_DAY_PERIODS, blank=True, default="")
    reason = models.TextField()
    work_handover_to = models.ForeignKey(
        "Employee", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="leave_handovers_received",
    )
    HANDOVER_STATUSES = [("pending", "Pending"), ("accepted", "Accepted"), ("declined", "Declined")]
    handover_status = models.CharField(max_length=10, choices=HANDOVER_STATUSES, default="pending")
    # These two record whichever answer the handover person gave, a decline
    # included -- the names date from when accepting was the only option.
    # Declining does not decide the leave: the approver sees the answer and
    # still makes the call (see website/services/handover.py).
    handover_accepted_at = models.DateTimeField(null=True, blank=True)
    handover_accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="accepted_leave_handovers",
    )
    status = models.CharField(max_length=10, default="Pending")   # Pending / Approved / Rejected
    rejection_reason = models.TextField(blank=True, default="")
    applied_on = models.DateTimeField(auto_now_add=True)

    def calendar_days(self):
        return (self.end_date - self.start_date).days + 1

    def working_dates(self):
        """The dates this leave actually takes the employee off work: the
        range minus their weekly offs (their own days, a roster entry, or
        the company rule -- week_off_dates_in_range) and the holidays that
        apply to them. The same days the leave balance counts."""
        if not self.start_date or not self.end_date or self.end_date < self.start_date:
            return []
        employee = self.employee
        ps = PayrollSettings.objects.filter(company=employee.company).first() if employee.company_id else None
        sunday_only = getattr(ps, "weekend_days", "sat_sun") == "sun"
        off = week_off_dates_in_range(employee, self.start_date, self.end_date, sunday_only)
        branch_specific = getattr(ps, "branch_specific_holidays", True) if ps else True
        holidays = {
            h.holiday_date
            for h in Holiday.objects.filter(
                holiday_date__range=(self.start_date, self.end_date), is_active=True,
            ).select_related("holiday_calendar__branch").prefetch_related("branches")
            if (not branch_specific or h.is_applicable_to_branch(employee.branch))
            and h.is_applicable_to_employee(employee)
        }
        out, day = [], self.start_date
        while day <= self.end_date:
            if day not in off and day not in holidays:
                out.append(day)
            day += timedelta(days=1)
        return out

    def total_days(self):
        """Working days only: weekly offs and holidays inside the range are
        not leave (a Friday-to-Monday leave over a weekend is 2 days)."""
        days = self.working_dates()
        if self.is_half_day:
            return Decimal("0.50") if len(days) == 1 else Decimal("0.00")
        return Decimal(len(days))

    def __str__(self):
        return f"{self.employee} - {self.leave_type} ({self.start_date} to {self.end_date})"



# atul



class LeaveRecord(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="leave_records")
    opening_balance = models.FloatField(default=0.0)
    leave_taken = models.FloatField(default=0.0)
    days_present = models.IntegerField(default=0)
    total_days = models.IntegerField(default=0)
    late_days = models.IntegerField(default=0)  
    comp_off = models.FloatField(default=0.0)  # Compensation off days
    leave_without_pay = models.FloatField(default=0.0)
    closing_balance = models.FloatField(default=0.0)  # Computed later
    leave_balance = models.FloatField(default=0.0)  # Computed later

    def __str__(self):
        return f"{self.employee.name} - Leave Record"


class LeaveSettings(models.Model):
    company = models.OneToOneField(
        'Company',
        on_delete=models.CASCADE,
        null=True,   # remove after migration
        blank=True,
    )

    carry_forward = models.BooleanField(default=True)
    reset_month = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(12)],
        null=True, blank=True    
    )

    # 🕒 Timestamp fields
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Carry Forward: {'Yes' if self.carry_forward else 'No'} | Reset Month: {self.reset_month or 'N/A'}"


class CompOff(models.Model):
    employee = models.ForeignKey("Employee", on_delete=models.CASCADE)
    from_date = models.DateField()  # Start date of comp-off
    to_date = models.DateField()  # End date of comp-off
    reason = models.TextField()  # Reason for comp-off

    def __str__(self):
        return f"{self.employee.name} ({self.employee.code}) - {self.from_date} to {self.to_date}"


class CompOffRequest(models.Model):
    verification_status = models.CharField(max_length=20, default="pending", choices=[
        ("pending", "Awaiting verification"), ("verified", "Verified"), ("returned", "Needs clarification"),
        ("legacy", "Decided before verification was introduced"),
    ])
    verified_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="compoff_verifications")
    verified_at = models.DateTimeField(null=True, blank=True)
    verification_note = models.TextField(blank=True, default="")
    clarification_note = models.TextField(blank=True, default="")
    clarification_submitted_at = models.DateTimeField(null=True, blank=True)
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="compoff_decisions")
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE)
    # applied_date = models.DateField(auto_now_add=True)  # When the request was made
    # requested_date = models.DateField()  # The date employee wants a comp-off
    from_date = models.DateField(null=True, blank=True)
    to_date = models.DateField(null=True, blank=True)
    reason = models.TextField(null=True, blank=True)
    rejection_reason = models.TextField(null=True, blank=True)
    count = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    # Only meaningful when from_date == to_date -- a half day across a
    # multi-day range doesn't mean anything, so callers must not set this
    # unless the two dates match (see submit_comp_off_request / the bulk
    # import's validation in website/views.py).
    is_half_day = models.BooleanField(default=False)
    status = models.CharField(
        max_length=20,
        choices=[('Pending', 'Pending'), ('Approved', 'Approved'), ('Rejected', 'Rejected')],
        default='Pending'
    )

    def save(self, *args, **kwargs):
        work_fields = ("employee_id", "from_date", "to_date", "start_time", "end_time", "reason")
        if self.pk and self.status == "Pending":
            previous = type(self).objects.filter(pk=self.pk).values(*work_fields, "verification_status").first()
            fields = kwargs.get("update_fields")
            changed = previous and any(
                previous[field] != getattr(self, field)
                for field in work_fields if fields is None or field in fields or field.removesuffix("_id") in fields
            )
            if changed and previous["verification_status"] == "verified":
                self.verification_status = "pending"
                self.verified_by = None
                self.verified_at = None
                self.verification_note = ""
                if fields is not None:
                    kwargs["update_fields"] = set(fields) | {"verification_status", "verified_by", "verified_at", "verification_note"}
        if self.from_date and self.to_date:
            if self.is_half_day:
                self.count = Decimal("0.50")
            else:
                self.count = (self.to_date - self.from_date).days + 1
        super().save(*args, **kwargs)


    def __str__(self):
        return f"CompOff Request - {self.employee.first_name} on {self.from_date}"


class CompOffRequestAttachment(models.Model):
    KIND_CHOICES = [("request", "Request attachment"), ("clarification", "Clarification attachment")]
    request = models.ForeignKey(CompOffRequest, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to="compoff_requests/")
    original_name = models.CharField(max_length=255, blank=True, default="")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default="request")
    uploaded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.original_name or self.file.name.rsplit("/", 1)[-1]


class LeaveBalance(models.Model):
    employee = models.ForeignKey("Employee", on_delete=models.CASCADE)
    opening_balance = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    leave_taken = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    number_of_days_present = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    total_number_of_days = models.IntegerField(default=0)
    late = models.IntegerField(default=0)
    # compoff = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    compoff = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    # compoff = models.ForeignKey("CompOffRequest", on_delete=models.CASCADE, null=True, blank=True)
    leave_without_pay = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    closing_balance = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    leave_balance = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    final_leave_balance = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))

    period_from_date = models.DateField(null=True, blank=True)
    period_to_date = models.DateField(null=True, blank=True)

    lwp_overridden = models.BooleanField(
        default=False,
        help_text="If True, LWP was manually set and recalculation will preserve it."
    )
    compoff_overridden = models.BooleanField(
        default=False,
        help_text="If True, Comp Off was manually set and recalculation will preserve it."
    )

    def __str__(self):
        return f"{self.employee.first_name} {self.employee.employee_code} - Leave Balance"


    # def calculate_leave_data(self, from_date, to_date):
    #     """Calculate leave balances based on attendance and settings."""
    #     attendance_records = Attendance.objects.filter(employee=self.employee, date__range=[from_date, to_date])

    #     # Sum up the count for the selected month range
    #     self.number_of_days_present = attendance_records.aggregate(Sum("count"))["count__sum"] or 0

    #     # Total number of days is derived from the selected range
    #     self.total_number_of_days = (to_date - from_date).days + 1

    #     # Leave taken = Total days - Present days
    #     self.leave_taken = self.total_number_of_days - self.number_of_days_present

    #     # Late days calculation
    #     self.late = attendance_records.aggregate(Sum("late"))["late__sum"] or 0

    #     # Compoff from the CompOff model
    #     self.compoff = CompOff.objects.filter(employee=self.employee, date__range=[from_date, to_date]).aggregate(Sum("days"))["days__sum"] or 0

    #     # Calculate LWP & Closing balance
    #     self.leave_without_pay = max(0, self.opening_balance + self.compoff - self.leave_taken - self.late)
    #     self.closing_balance = max(0, self.opening_balance + self.compoff - self.leave_taken - self.late)

    #     # If closing is positive, LWP = 0, else LWP takes the negative value of closing
    #     if self.closing_balance > 0:
    #         self.leave_without_pay = 0
    #     else:
    #         self.leave_without_pay = abs(self.closing_balance)
    #         self.closing_balance = 0

    #     # Leave balance = Closing balance + 2
    #     self.leave_balance = self.closing_balance + 2

    #     self.save()
    
    def __str__(self):
        return f"{self.employee.first_name} - Balance: {self.leave_balance}"

    @property
    def total_period_days(self):
        if self.period_from_date and self.period_to_date:
            return (self.period_to_date - self.period_from_date).days + 1
        return self.total_number_of_days


"""
Add this model to your models.py
This creates a monthly snapshot for historical tracking
"""

class LeaveBalanceHistory(models.Model):
    """
    Monthly snapshot of leave balance
    Allows viewing historical leave data by month
    """
    employee = models.ForeignKey("Employee", on_delete=models.CASCADE)
    month = models.DateField(help_text="First day of the month")
    
    # Same fields as LeaveBalance for historical tracking
    opening_balance = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    leave_taken = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    number_of_days_present = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    total_number_of_days = models.IntegerField(default=0)
    late = models.IntegerField(default=0)
    compoff = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    leave_without_pay = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    closing_balance = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    leave_balance = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    final_leave_balance = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        unique_together = ['employee', 'month']
        ordering = ['-month', 'employee']
        indexes = [
            models.Index(fields=['employee', 'month']),
            models.Index(fields=['month']),
        ]
    
    def __str__(self):
        return f"{self.employee.first_name} - {self.month.strftime('%B %Y')}"




class LeaveCreditPolicy(models.Model):
    """
    Defines monthly leave credit rules for each company.
    HR can configure thresholds directly from the Admin panel.
    """
    company = models.OneToOneField("Company", on_delete=models.CASCADE, related_name="leave_credit_policy")
    credit_1_limit = models.PositiveIntegerField(default=15, help_text="Up to this many days present = 0 credit")
    credit_2_limit = models.PositiveIntegerField(default=25, help_text="Up to this many days present = 1 credit")
    
    credit_low = models.DecimalField(max_digits=4, decimal_places=2, default=0, help_text="Leave credit if ≤ first limit (default 0)")
    credit_mid = models.DecimalField(max_digits=4, decimal_places=2, default=1, help_text="Leave credit if between first & second limit (default 1)")
    credit_high = models.DecimalField(max_digits=4, decimal_places=2, default=2, help_text="Leave credit if above second limit (default 2)")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Leave Credit Policy"
        verbose_name_plural = "Leave Credit Policies"

    def __str__(self):
        return f"{self.company.name} Leave Credit Policy"



# class AdvanceMaster(models.Model):
#     employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="advances")
#     total_amount = models.DecimalField(max_digits=10, decimal_places=2)
#     start_month = models.DateField(blank=True, null=True)
#     remarks = models.TextField(blank=True, null=True)
#     created_on = models.DateTimeField(auto_now_add=True)
#     is_closed = models.BooleanField(default=False)

#     def __str__(self):
#         return f"{self.employee} - ₹{self.total_amount}"

#     @property
#     def paid_amount_db(self):
#         return sum(i.amount for i in self.installments.filter(is_paid=True))

#     @property
#     def remaining_amount_db(self):
#         remaining = self.total_amount - self.paid_amount_db
#         return remaining if remaining > 0 else 0


# class AdvanceInstallment(models.Model):
#     advance = models.ForeignKey(AdvanceMaster, on_delete=models.CASCADE, related_name='installments')
#     month = models.DateField()
#     amount = models.DecimalField(max_digits=10, decimal_places=2)
#     is_paid = models.BooleanField(default=False)
#     is_skipped = models.BooleanField(default=False)  #  NEW FIELD
#     paid_on = models.DateField(blank=True, null=True)
#     remarks = models.TextField(blank=True, null=True)

    # def __str__(self):
    #     status = "Paid" if self.is_paid else ("Skipped" if self.is_skipped else "Pending")
    #     return f"{self.advance.employee.first_name} - {self.month} ({status})"



class PayrollSettings(models.Model):
    company = models.OneToOneField("Company", on_delete=models.CASCADE)
    is_auto = models.BooleanField(default=True)
    from_date = models.IntegerField(null=True, blank=True)
    to_date = models.IntegerField(null=True, blank=True)
    max_leave_balance = models.IntegerField(default=15)
    earned_leaves_per_year = models.PositiveIntegerField(default=24)
    grace_period_minutes = models.IntegerField(default=15)


    branch_specific_holidays = models.BooleanField(
        default=True,
        help_text="When True, regional holidays only apply to their specific branch. "
                  "When False, all holidays apply to all branches."
    )

    WEEKEND_CHOICES = [
        ('sat_sun', 'Saturday & Sunday'),
        ('sun', 'Sunday Only'),
    ]
    weekend_days = models.CharField(
        max_length=10,
        choices=WEEKEND_CHOICES,
        default='sat_sun',
        verbose_name="Weekend Days",
        help_text="Which days count as weekends (not worked)."
    )

    financial_year_start_month = models.PositiveIntegerField(
        default=4,  # April (month number 1-12)
        validators=[MinValueValidator(1), MaxValueValidator(12)],
        help_text="Financial year start month (1=January, 4=April, etc.)"
    )


    carry_forward = models.BooleanField(default=True)
    reset_month = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(12)],
        null=True, blank=True
    )

    late_marks_affect_lwp = models.BooleanField(
        default=True,
        help_text="If unchecked, late marks will never deduct from leave balance / cause LWP, regardless of count."
    )

    # How long after the day in question an employee may still raise an
    # attendance correction or a comp-off for it. Counted from the date of
    # the attendance (or the last day worked, for a comp-off) and inclusive,
    # so 10 days means a 4 April query can be raised up to and including
    # 14 April.
    #
    # The migration that adds this writes 10 into every existing company,
    # so the deadline is live as soon as it is applied. Clearing the field
    # turns it off again for that one company.
    #
    # This is a deadline for employees, not an immutability rule: HR and
    # Admin raising on somebody's behalf are not bound by it, because a
    # genuine dispute can surface late and needs a route in. The payroll
    # lock is the rule that binds everyone (website/utils/payroll_lock.py).
    request_window_days = models.PositiveIntegerField(
        null=True, blank=True, default=10,
        validators=[MinValueValidator(1)],
        verbose_name="Correction / comp-off window (days)",
        help_text="Days after the date itself that an employee may still raise an "
                  "attendance correction or comp-off for it. 10 means a 4 Apr query "
                  "closes on 14 Apr. Leave empty for no deadline.",
    )

    # ── Attendance status thresholds ──────────────────────────────────
    # How many hours worked earns which status. These used to be hardcoded
    # in Attendance.calculate_status() as a 9-hour day with 70% / 50%
    # cut-offs; the defaults below reproduce that exactly, so nothing
    # changes until a company edits them.
    #
    # Read as a ladder, longest first:
    #   >= full_day_hours - grace      -> Present
    #   >= late_present_min_hours      -> Late Present
    #   >= half_day_min_hours          -> Half Day  (worth half_day_count)
    #   anything less                  -> Absent
    full_day_hours = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal("9.00"),
        validators=[MinValueValidator(Decimal("0.50")), MaxValueValidator(Decimal("24.00"))],
        verbose_name="Full day hours",
        help_text="Hours that make a full working day. Also the duty length lateness is measured against.",
    )
    late_present_min_hours = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal("6.30"),
        validators=[MinValueValidator(Decimal("0.00")), MaxValueValidator(Decimal("24.00"))],
        verbose_name="Late Present from (hours)",
        help_text="Work at least this many hours, but short of a full day, to still be credited a full day as Late Present.",
    )
    half_day_min_hours = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal("4.50"),
        validators=[MinValueValidator(Decimal("0.00")), MaxValueValidator(Decimal("24.00"))],
        verbose_name="Half Day from (hours)",
        help_text="Work at least this many hours for a Half Day. Below this the day is Absent.",
    )
    half_day_count = models.DecimalField(
        max_digits=3, decimal_places=2, default=Decimal("0.50"),
        validators=[MinValueValidator(Decimal("0.00")), MaxValueValidator(Decimal("1.00"))],
        verbose_name="Half Day credit",
        help_text="Day-count a Half Day is worth for payroll (0.50 = half a day's pay).",
    )

    def clean(self):
        from django.core.exceptions import ValidationError

        super().clean()
        # The ladder only makes sense strictly descending -- a Half Day
        # threshold above the Late Present one would make Half Day
        # unreachable, silently changing how everyone's attendance counts.
        if self.half_day_min_hours > self.late_present_min_hours:
            raise ValidationError({
                "half_day_min_hours": "Half Day hours must not be more than Late Present hours."
            })
        if self.late_present_min_hours > self.full_day_hours:
            raise ValidationError({
                "late_present_min_hours": "Late Present hours must not be more than a full day."
            })

    # Salary master settings
    pf_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=12.00)
    esic_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=3.67)
    gratuity_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=4.61)
    professional_tax = models.DecimalField(max_digits=10, decimal_places=2, default=200.00)
    esic_threshold = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("21000.00"),
        verbose_name="ESIC wage ceiling",
        help_text="Gross pay at or below which ESIC is deducted. Above it, no "
                  "ESIC. The default matches the figure the calculation used "
                  "before this became a field.",
    )
    bonus_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=8.33)

    basic_percentage = models.FloatField(default=50.0)
    hra_percentage = models.FloatField(default=60.0)
    basic_cap = models.FloatField(
        default=21000.0,
        help_text="Ceiling used when deriving Basic from Gross CTC during salary structuring "
                  "(Basic = MIN(Gross CTC x Basic %, this cap)). Not used for PF."
    )
    pf_wage_ceiling = models.FloatField(
        default=15000.0,
        help_text="Statutory PF wage ceiling. Employee/employer PF contribution is "
                  "PF % of MIN(Basic, this ceiling) — e.g. 15000 x 12% = 1800."
    )

    # 🕒 Timestamp fields
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def get_payroll_period(self):
        """
        Return (from_date, to_date) for the current payroll period.
        If from_date and to_date day numbers are set, they take priority over
        is_auto.  is_auto is only the fallback when no day numbers are configured.
        """
        today = date.today()

        from_day = self.from_date
        to_day = self.to_date

        if from_day and to_day:
            # Custom period (e.g. 27 → 26 cross-month, or 1 → 31 same-month)
            if today.day >= from_day:
                start_month = today.month
                start_year = today.year
            else:
                start_month = today.month - 1
                start_year = today.year
                if start_month == 0:
                    start_month = 12
                    start_year -= 1

            if from_day <= to_day:
                end_month = start_month
                end_year = start_year
            else:
                end_month = start_month + 1
                end_year = start_year
                if end_month == 13:
                    end_month = 1
                    end_year += 1

            return (day_in_month(start_year, start_month, from_day),
                    day_in_month(end_year, end_month, to_day))

        # Fallback: calendar month
        first_day = today.replace(day=1)
        next_month = first_day.replace(day=28) + timedelta(days=4)
        last_day = next_month - timedelta(days=next_month.day)
        return first_day, last_day

    def __str__(self):
        return f"Payroll Settings for {self.company.name}"
    


# class SalaryIncrement(models.Model):
#     employee = models.ForeignKey("Employee", on_delete=models.CASCADE)
#     new_gross_ctc_pm = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="New Gross CTC (P.M)")
#     new_gross_ctc_pa = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="New Gross CTC (P.A)")
#     effective_date = models.DateField(null=True, blank=True)
#     is_processed = models.BooleanField(default=False,null=True, blank=True)
#     created_at = models.DateTimeField(auto_now_add=True,null=True, blank=True)

#     def __str__(self):
#         return f"{self.employee} - ₹{self.new_gross_ctc_pm} from {self.effective_date}"

class SalaryIncrement(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE)

    effective_date = models.DateField()  
    created_at = models.DateTimeField(auto_now_add=True)

    # Main field: stores all salary values (exact snapshot)
    change_set = JSONField()

    is_processed = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"Increment for {self.employee} effective {self.effective_date}"


class SalaryHistory(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE,null=True, blank=True)
    data = models.JSONField(null=True, blank=True)   # store all salary fields here
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)

    def __str__(self):
        return f"{self.employee} - {self.start_date} to {self.end_date}"





class AdvanceMaster(models.Model):
    STATUS_AWAITING_APPROVAL = 'awaiting_approval'
    STATUS_ACTIVE = 'active'
    STATUS_COMPLETED = 'completed'
    STATUS_REJECTED = 'rejected'
    # An advance created by someone without Advances -> Approve waits as
    # "awaiting approval" and is not deducted from salary until approved.
    STATUS_CHOICES = [
        (STATUS_AWAITING_APPROVAL, 'Awaiting approval'),
        (STATUS_ACTIVE, 'Active'),
        (STATUS_COMPLETED, 'Completed'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='advances')
    advance_amount = models.PositiveIntegerField()  # store in rupees (int)
    start_date = models.DateField(default=timezone.now)
    default_months = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    outstanding_amount = models.IntegerField()  # updated as payments happen

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Advance {self.id} - {self.employee} - ₹{self.advance_amount}"

class AdvanceSchedule(models.Model):
    STATUS_PENDING = 'pending'
    STATUS_PAID = 'paid'
    STATUS_SKIPPED = 'skipped'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_PAID, 'Paid'),
        (STATUS_SKIPPED, 'Skipped'),
    ]

    advance = models.ForeignKey(AdvanceMaster, on_delete=models.CASCADE, related_name='schedules')
    due_month = models.DateField()  # use first day of month for the EMI month
    scheduled_amount = models.PositiveIntegerField()  # rupees
    paid_amount = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)

    class Meta:
        ordering = ['due_month']

    def remaining(self):
        return max(0, self.scheduled_amount - self.paid_amount)

    def __str__(self):
        return f"{self.advance} | {self.due_month:%Y-%m} - ₹{self.scheduled_amount} ({self.status})"

class AdvancePayment(models.Model):
    advance = models.ForeignKey(AdvanceMaster, on_delete=models.CASCADE, related_name='payments')
    amount = models.PositiveIntegerField()
    date = models.DateTimeField(default=timezone.now)
    note = models.TextField(blank=True, null=True)

    def __str__(self):
        return f"Payment {self.amount} on {self.date.date()} for {self.advance}"






# models.py (append)
from decimal import Decimal
from django.db import models
from django.utils import timezone

class PayrollRun(models.Model):
    STATUS_DRAFT = "draft"
    STATUS_FINALIZED = "finalized"
    STATUS_CHOICES = [(STATUS_DRAFT, "Draft"), (STATUS_FINALIZED, "Finalized")]

    company = models.ForeignKey(Company, on_delete=models.CASCADE, null=True, blank=True)
    month = models.DateField(help_text="First day of month representing payroll month")
    start_date = models.DateField()
    end_date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT)

    class Meta:
        ordering = ["-month"]

    def __str__(self):
        return f"{self.company.short_name if self.company else 'Company'} - Payroll {self.month:%b %Y} [{self.status}]"


class PayrollRecord(models.Model):
    payment_date = models.DateField(null=True, blank=True, verbose_name="Confirmed salary payment date")
    payroll = models.ForeignKey("PayrollRun", on_delete=models.CASCADE, related_name="records")
    employee = models.ForeignKey("Employee", on_delete=models.CASCADE)

    # SECTION 1 - employee master snapshot
    employee_code = models.CharField(max_length=50, blank=True)
    employee_name = models.CharField(max_length=255, blank=True)
    company_name = models.CharField(max_length=255, blank=True)
    designation = models.CharField(max_length=255, blank=True)
    branch_name = models.CharField(max_length=255, blank=True)
    date_of_joining = models.DateField(null=True, blank=True)
    month_display = models.CharField(max_length=20, blank=True)

    # SECTION 2 - salary breakup (monthly)
    gross_ctc = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    opted_for_pf = models.BooleanField(default=False)
    opted_for_esic = models.BooleanField(default=False)
    basic_pm = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    hra_pm = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    sp_allowance_pm = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    stat_bonus_pm = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    allowance1_pm = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    allowance2_pm = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    total_gross_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    # SECTION 3 - attendance & leave
    total_days = models.IntegerField(default=0)
    present_days = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0.00"))
    leave_taken = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0.00"))

    # NEW: leave_without_pay from LeaveBalance (LWP)
    leave_without_pay = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0.00"))

    # SECTION 4 - processed salary (prorated using LWP)
    basic_processed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    hra_processed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    sp_allowance_processed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    stat_bonus_processed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    allowance1_processed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    allowance2_processed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    gross_processed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    # SECTION 5 - deductions (employee-side editable)
    pf_employee = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    professional_tax = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    advance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    esic_employee = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    tds = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    other_deductions = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    total_deductions = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    # SECTION 6 - net pay
    net_salary = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))

    # audit/manual
    manual_override = models.JSONField(default=dict, blank=True)
    calculation_breakdown = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["employee__first_name"]

    def __str__(self):
        # avoid referencing removed fields
        return f"{self.employee} - {self.payroll.month:%b %Y}"
    









class HolidayType(models.Model):
    """
    Holiday type/category for classification
    
    Examples:
    - National Holiday (all branches)
    - Regional/State Holiday (branch-specific)
    - Company Holiday (all branches)
    - Emergency Holiday (branch-specific, add anytime)
    """
    TYPES = [
        ('national', 'National Holiday'),
        ('regional', 'Regional/State Holiday'),
        ('company', 'Company Holiday'),
        ('emergency', 'Emergency Holiday'),
        ('other', 'Other'),
    ]
    
    name = models.CharField(max_length=100, unique=True)
    type_category = models.CharField(max_length=20, choices=TYPES, default='national')
    description = models.TextField(blank=True)
    color_code = models.CharField(max_length=7, default='#2196F3',
                                 help_text="Hex color for calendar display")
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['name']
        verbose_name_plural = "Holiday Types"
        indexes = [models.Index(fields=['type_category'])]
    
    def __str__(self):
        return self.name


# ============================================
# NEW MODEL 2: HolidayCalendar
# ============================================

class HolidayCalendar(models.Model):
    """
    Holiday calendar specific to a branch and year
    
    Example:
    - Mumbai Branch, 2025
    - Chennai Branch, 2025
    - Delhi Branch, 2025
    
    Each branch has its own holiday calendar!
    """
    branch = models.ForeignKey('Branch', on_delete=models.CASCADE,
                              related_name='holiday_calendars')
    year = models.IntegerField()
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT)
    
    class Meta:
        unique_together = ('branch', 'year')
        ordering = ['-year']
        indexes = [models.Index(fields=['branch', 'year'])]
    
    def __str__(self):
        return f"{self.branch.branch_name} - {self.year}"


# ============================================
# NEW MODEL 3: Holiday
# ============================================

class Holiday(models.Model):
    """
    Individual holidays in a branch calendar
    
    Examples:
    1. National Holiday (all branches):
       - Independence Day (Aug 15)
       - is_national = True
    
    2. Regional Holiday (specific branch):
       - Pongal (Chennai branch only)
       - is_national = False
       - applicable_branches = [Chennai]
    
    3. Ad-hoc Holiday (add anytime, e.g., today/tomorrow):
       - Heavy Rain Closure (Mumbai, today)
       - status = 'emergency'
    """
    HOLIDAY_STATUS = [
        ('declared', 'Declared'),
        ('optional', 'Optional'),
        ('emergency', 'Emergency'),
    ]
    
    holiday_calendar = models.ForeignKey(HolidayCalendar, on_delete=models.SET_NULL,
                                        related_name='holidays', null=True, blank=True)
    holiday_date = models.DateField()
    name = models.CharField(max_length=200)  # e.g., "Pongal", "Heavy Rain"
    holiday_type = models.ForeignKey(HolidayType, on_delete=models.PROTECT)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=HOLIDAY_STATUS, default='declared')
    
    # Applicability (BRANCH-BASED ONLY)
    is_national = models.BooleanField(default=False,
                                     help_text="True = all branches get this")
    branches = models.ManyToManyField(
        'Branch', blank=True, related_name='holidays',
        help_text="Only these branches get the holiday (when it isn't for all branches).",
    )

    # Applicability (EMPLOYEE-BASED) — for religious/optional holidays like
    # Eid or Ganesh Chaturthi that only some employees observe. When False,
    # only the employees in `specific_employees` get this holiday; the
    # branch-based applicability above still applies on top of this.
    applies_to_all_employees = models.BooleanField(
        default=True,
        help_text="False = only the manually selected employees get this holiday.",
    )
    specific_employees = models.ManyToManyField(
        'Employee', blank=True, related_name='specific_holidays',
        help_text="Employees who get this holiday, when 'Applies to all employees' is off.",
    )

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT)

    class Meta:
        ordering = ['holiday_date']
        indexes = [
            models.Index(fields=['holiday_date']),
        ]
        constraints = [
            # Only enforced among active holidays -- otherwise an archived
            # holiday would permanently block ever adding a new one on the
            # same date again.
            models.UniqueConstraint(fields=['holiday_date'], condition=models.Q(is_active=True),
                                     name='unique_active_holiday_date'),
        ]
    
    def __str__(self):
        return f"{self.name} - {self.holiday_date}"
    
    def is_applicable_to_branch(self, branch):
        """All branches when national; otherwise the selected branches,
        or -- for older holidays with none selected -- the calendar's
        branch, and every branch when there's no calendar either."""
        if self.is_national:
            return True
        selected = [b.pk for b in self.branches.all()]  # uses a prefetch when there is one
        if selected:
            return branch is not None and branch.pk in selected
        if self.holiday_calendar is None:
            return True
        return self.holiday_calendar.branch == branch

    def branch_names(self):
        if self.is_national:
            return ""
        return ", ".join(b.branch_name for b in self.branches.all())

    def is_applicable_to_employee(self, employee):
        if self.applies_to_all_employees:
            return True
        return self.specific_employees.filter(id=employee.id).exists()

    def backfill_attendance(self):
        """Create a 'Holiday' Attendance row for every employee this holiday
        applies to, for whichever of them don't already have an Attendance
        record on this date — e.g. because nobody expected to need to
        upload punch data for a holiday, so the day's file was never
        uploaded. Existing rows (real punches, corrections, etc.) are never
        touched or overwritten. Returns the number of rows created.

        Holidays in the future get nothing yet: a row dated next month makes
        that month look like it has started (the leave balance report showed
        "27 Dec - 26 Jan" in November because New Year's Day had been added
        in advance). The daily backfill_holiday_attendance_task creates the
        rows once the date arrives."""
        from django.utils.timezone import localdate
        if self.holiday_date > localdate():
            return 0
        from django.apps import apps
        Employee = apps.get_model('website', 'Employee')
        Attendance = apps.get_model('website', 'Attendance')
        PayrollSettings = apps.get_model('website', 'PayrollSettings')

        employees = Employee.objects.filter(
            status='Active', date_of_joining__lte=self.holiday_date,
        ).select_related('branch', 'company')

        # One PayrollSettings lookup per company, not per employee.
        branch_specific_cache = {}
        created = 0

        for employee in employees:
            company_id = employee.company_id
            if company_id not in branch_specific_cache:
                ps = PayrollSettings.objects.filter(company_id=company_id).first()
                branch_specific_cache[company_id] = getattr(ps, 'branch_specific_holidays', True) if ps else True
            branch_specific = branch_specific_cache[company_id]

            if branch_specific and not self.is_applicable_to_branch(employee.branch):
                continue
            if not self.is_applicable_to_employee(employee):
                continue

            _, was_created = Attendance.objects.get_or_create(employee=employee, date=self.holiday_date)
            if was_created:
                created += 1

        return created


# ============================================
# NEW MODEL 4: MonthlyEarnedLeaves
# ============================================

class MonthlyEarnedLeaves(models.Model):
    """
    Monthly earned leave credits auto-generated from PayrollSettings
    
    Flow:
    1. Admin creates PayrollSettings with financial_year_start_month = 4 (April)
    2. MonthlyEarnedLeaves auto-generated with 12 months
    3. Each month has default credit value
    4. Admin can customize per month
    5. Leave balance calculation reads from here
    
    Example for April-March year:
    - April: 2 leaves
    - May: 1 leave
    - June: 2 leaves
    - ...
    - March: 1 leave
    """
    MONTHS = [
        (1, 'January'),
        (2, 'February'),
        (3, 'March'),
        (4, 'April'),
        (5, 'May'),
        (6, 'June'),
        (7, 'July'),
        (8, 'August'),
        (9, 'September'),
        (10, 'October'),
        (11, 'November'),
        (12, 'December'),
    ]
    
    payroll_settings = models.ForeignKey(PayrollSettings, on_delete=models.CASCADE,
                                        related_name='monthly_earned_leaves')
    month = models.IntegerField(choices=MONTHS)
    year = models.IntegerField()
    earned_leaves = models.DecimalField(max_digits=5, decimal_places=2,
                                       default=Decimal('0.00'))
    
    is_auto_generated = models.BooleanField(default=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        unique_together = ('payroll_settings', 'month', 'year')
        ordering = ['year', 'month']
        indexes = [
            models.Index(fields=['payroll_settings', 'year', 'month']),
        ]
    
    def __str__(self):
        month_name = dict(self.MONTHS).get(self.month, 'Month')
        return f"{self.payroll_settings.company.name} - {month_name} {self.year}: {self.earned_leaves} leaves"
    
    @classmethod
    def generate_for_payroll_settings(cls, payroll_settings, start_year=None):
        """
        Auto-generate earned leaves for ONE financial year
        Example: Apr 2025 → Mar 2026
        """

        if not payroll_settings.financial_year_start_month:
            return 0

        fy_start_month = payroll_settings.financial_year_start_month
        earned_per_year = payroll_settings.earned_leaves_per_year or 0
        earned_per_month = (
            Decimal(str(earned_per_year)) / Decimal('12')
        ).quantize(Decimal('0.01'))

        if not start_year:
            today = date.today()
            start_year = today.year if today.month >= fy_start_month else today.year - 1

        created_count = 0

        for i in range(12):
            month = fy_start_month + i
            year = start_year

            if month > 12:
                month -= 12
                year += 1

            obj, created = cls.objects.get_or_create(
                payroll_settings=payroll_settings,
                month=month,
                year=year,
                defaults={
                    'earned_leaves': earned_per_month,
                    'is_auto_generated': True
                }
            )

            if created:
                created_count += 1

        return created_count
    
    @classmethod
    def sync_with_payroll_settings(cls, payroll_settings):
        """
        Update auto-generated monthly leaves when payroll policy changes
        """
        annual = payroll_settings.earned_leaves_per_year
        monthly = (Decimal(annual) / Decimal('12')).quantize(Decimal('0.01'))

        cls.objects.filter(
            payroll_settings=payroll_settings,
            is_auto_generated=True
        ).update(earned_leaves=monthly)


# ============================================
# NEW MODEL 5: HalfDayScenario
# ============================================

class HalfDayScenario(models.Model):
    """
    Handle half-day scenarios per branch
    
    Examples:
    - Rain/Flood (Chennai branch, today/tomorrow)
    - Election Day (Delhi branch, today)
    - Office maintenance (Mumbai branch)
    
    Branch-based only (not religion-based)
    Can be added anytime (even today!)
    """
    SCENARIO_TYPES = [
        ('rain_closure', 'Rain/Flood Closure'),
        ('election_day', 'Election Day'),
        ('emergency_closure', 'Emergency Closure'),
        ('office_maintenance', 'Office Maintenance'),
        ('safety_emergency', 'Safety Emergency'),
        ('other', 'Other'),
    ]
    
    branch = models.ForeignKey('Branch', on_delete=models.SET_NULL,
                              related_name='half_day_scenarios', null=True, blank=True)
    scenario_date = models.DateField()
    scenario_type = models.CharField(max_length=30, choices=SCENARIO_TYPES)
    description = models.TextField(help_text="e.g., Heavy rain, Election voting")
    
    credit_count = models.DecimalField(max_digits=3, decimal_places=2,
                                      default=Decimal('0.50'),
                                      help_text="Count: 0.5=half day, 1.0=full day")
    
    is_approved = models.BooleanField(default=False)
    
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT)
    approved_by = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True,
                                   related_name='approved_half_day_scenarios')

    class Meta:
        ordering = ['-scenario_date']
        indexes = [
            models.Index(fields=['branch', 'scenario_date'], name='hal_branch_scenario_idx'),
            models.Index(fields=['is_approved', 'scenario_date'], name='website_hal_is_appr_7f6ba9_idx'),
        ]
        constraints = [
            # Both conditioned on is_active too -- an archived scenario must
            # not permanently block adding a new one on the same date/branch.
            models.UniqueConstraint(
                fields=['branch', 'scenario_date'],
                condition=models.Q(branch__isnull=False, is_active=True),
                name='unique_active_branch_scenario_date',
            ),
            models.UniqueConstraint(
                fields=['scenario_date'],
                condition=models.Q(branch__isnull=True, is_active=True),
                name='unique_active_allbranch_scenario_date',
            ),
        ]

    def __str__(self):
        branch_name = self.branch.branch_name if self.branch else 'All Branches'
        return f"{branch_name} - {self.scenario_date}: {self.scenario_type}"


# ── Lookups shared by every attendance row in a bulk run ────────────────
# Recalculating a row reads its company's PayrollSettings and that date's
# holidays and half-days. During an upload or a "Recalculate Attendance"
# run the same few answers are needed thousands of times, so bulk writers
# (see website.signals.suspend_leave_balance_auto_recalc) switch this cache
# on for the duration of their loop. Outside a bulk run nothing is cached.
import threading as _threading

_attendance_rule_cache = _threading.local()


class attendance_rule_cache:
    def __enter__(self):
        if getattr(_attendance_rule_cache, "depth", 0) == 0:
            _attendance_rule_cache.store = {}
        _attendance_rule_cache.depth = getattr(_attendance_rule_cache, "depth", 0) + 1
        return self

    def __exit__(self, *exc_info):
        _attendance_rule_cache.depth -= 1
        if _attendance_rule_cache.depth == 0:
            _attendance_rule_cache.store = None


def _rule_lookup(key, compute):
    store = getattr(_attendance_rule_cache, "store", None)
    if store is None:
        return compute()
    if key not in store:
        store[key] = compute()
    return store[key]


def rostered_week_off_day(employee, day):
    """The weekday number rostered as this employee's weekly off on `day`,
    or None when the roster does not say.

    THE SHIFT ROSTER WINS wherever it covers the date, for the same reason
    it wins for night duty (see NightShiftResolver in
    services/biometric_sync.py): a rotating crew's off day moves with the
    shift, and a standing tick on the employee cannot express that.

    `is_active OR auto_archived`, deliberately, matching the night-shift
    resolver. An entry the nightly tidy-up archived because its dates went
    by is still the true record of what the roster said for those dates, so
    recalculating them later has to reach the same answer. Only a manual
    archive -- somebody deciding the entry was wrong -- takes it out of the
    reckoning.
    """
    if employee is None:
        return None

    def compute():
        rows = ShiftAssignment.objects.filter(
            models.Q(is_active=True) | models.Q(auto_archived=True),
            employee_id=employee.id,
            start_date__lte=day,
            end_date__gte=day,
            week_off_day__isnull=False,
        ).order_by("-start_date", "-id").values_list("week_off_day", flat=True)
        return rows.first()

    return _rule_lookup(("roster-week-off", employee.id, day), compute)


def prime_roster_week_offs(employee_ids, day):
    """Inside attendance_rule_cache(): answer rostered_week_off_day() for
    all of these employees on `day` from one query instead of one each --
    for pages that work out a single day for everybody (the dashboards'
    Absent Today list)."""
    store = getattr(_attendance_rule_cache, "store", None)
    if store is None:
        return
    found = {}
    for emp_id, off_day in (
        ShiftAssignment.objects.filter(
            models.Q(is_active=True) | models.Q(auto_archived=True),
            employee_id__in=list(employee_ids),
            start_date__lte=day,
            end_date__gte=day,
            week_off_day__isnull=False,
        ).order_by("-start_date", "-id").values_list("employee_id", "week_off_day")
    ):
        found.setdefault(emp_id, off_day)  # newest entry wins, as in rostered_week_off_day
    for emp_id in employee_ids:
        store.setdefault(("roster-week-off", emp_id, day), found.get(emp_id))


WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def parse_week_off_days(value):
    """"5,6" -> frozenset({5, 6}); blank or unreadable -> None (follow the
    company's weekend rule)."""
    days = set()
    for part in str(value or "").split(","):
        part = part.strip()
        if part.isdigit() and 0 <= int(part) <= 6:
            days.add(int(part))
    return frozenset(days) or None


def describe_week_off_days(value):
    """"5,6" -> "Saturday, Sunday"; blank -> ""."""
    days = parse_week_off_days(value)
    return ", ".join(WEEKDAY_NAMES[d] for d in sorted(days)) if days else ""


def week_off_weekdays(employee, day, payroll_settings=None):
    """Which weekdays are this employee's weekly off on `day`, as a
    frozenset of Python weekday numbers (Monday 0 ... Sunday 6), or None to
    mean "nothing specific -- use the company's weekend rule".

    Resolved most specific first:

        1. the shift roster entry covering this date (one day)
        2. the employee's own Weekly Off Days (one or more)
        3. neither, so the company's weekend setting applies

    One function so attendance, payroll day-counting and leave all agree.
    Letting them each decide separately is how a Wednesday weekly off ends
    up credited as a free day on the register and docked as leave on the
    payslip.
    """
    rostered = rostered_week_off_day(employee, day)
    if rostered is not None:
        return frozenset({rostered})
    if employee is not None:
        return employee.week_off_weekdays
    return None


def week_off_dates_in_range(employee, from_date, to_date, sunday_only):
    """Every day in [from_date, to_date] that is this employee's weekly off.

    The range form exists because the single-day one costs a query per day:
    walking a 31-day payroll period for 200 employees through
    is_week_off() was 31 roster lookups each. This reads the overlapping
    roster entries once and answers the whole period from memory, which is
    what payroll and leave-day counting need.

    Same precedence as week_off_weekdays(): roster entry, then the
    employee's own day, then the company rule.
    """
    assignments = list(
        ShiftAssignment.objects.filter(
            models.Q(is_active=True) | models.Q(auto_archived=True),
            employee_id=employee.id,
            start_date__lte=to_date,
            end_date__gte=from_date,
            week_off_day__isnull=False,
        ).order_by("-start_date", "-id")
        .values_list("start_date", "end_date", "week_off_day")
    )

    def rostered(day):
        for start, end, off_day in assignments:
            if start <= day <= end:
                return frozenset({off_day})
        return None

    own = employee.week_off_weekdays
    days = set()
    day = from_date
    while day <= to_date:
        specific = rostered(day)
        if specific is None:
            specific = own
        if specific is not None:
            if day.weekday() in specific:
                days.add(day)
        elif (day.weekday() == 6) if sunday_only else (day.weekday() >= 5):
            days.add(day)
        day += timedelta(days=1)
    return days


def is_week_off(employee, day, sunday_only):
    """Is `day` this employee's weekly off? `sunday_only` is the company's
    setting, used only when nothing more specific applies."""
    specific = week_off_weekdays(employee, day)
    if specific is not None:
        return day.weekday() in specific
    return (day.weekday() == 6) if sunday_only else (day.weekday() >= 5)


def attendance_day_in_progress(day, in_time, out_time):
    """True while an employee who has punched in is still within their
    working day, so their status is provisionally Present:

    - any punch-in dated today;
    - a night shift: punched in yesterday at or after
      BIOMETRIC_NIGHT_IN_FROM, no out-punch yet, and it is still before
      BIOMETRIC_NIGHT_OUT_UNTIL this morning (when that out-punch is due).

    00:00 in and out is how attendance files mark "no punch", so it never
    counts as a punch-in.
    """
    midnight = datetime.time(0, 0, 0)
    if not in_time or (in_time == midnight and out_time in (None, midnight)):
        return False
    from django.utils import timezone
    now_local = timezone.localtime()
    today = now_local.date()
    if day == today:
        return True
    if day == today - datetime.timedelta(days=1) and out_time is None:
        from website.services.biometric_sync import night_in_from, night_out_until
        return in_time >= night_in_from() and now_local.time() < night_out_until()
    return False


class Attendance(models.Model):
    employee = models.ForeignKey("Employee", on_delete=models.CASCADE)
    date = models.DateField(default=now)
    in_time = models.TimeField(null=True, blank=True)
    out_time = models.TimeField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=[
            ("Present", "Present"),
            ("Late Present", "Late Present"),
            ("Half Day", "Half Day"),
            ("Absent", "Absent"),
            ("Holiday", "Holiday"),
            ("Weekend", "Weekend"),
            ("Present (Half-Day)", "Present (Half-Day)"),

        ],
        default="Absent"
    )
    count = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    late = models.IntegerField(default=0)  # Minutes late


    is_holiday = models.BooleanField(default=False)
    holiday = models.ForeignKey(Holiday, null=True, blank=True, on_delete=models.SET_NULL)

    is_half_day = models.BooleanField(default=False)
    half_day_scenario = models.ForeignKey(HalfDayScenario, null=True, blank=True, on_delete=models.SET_NULL)

    status_overridden = models.BooleanField(
        default=False,
        help_text="If True, status/count was manually set (e.g. payroll late-day forgiveness) "
                   "and calculate_status() will preserve it instead of recomputing from in/out time.",
    )

    # Set by every path that writes punch times by hand -- an approved
    # correction request or an Excel upload. The biometric sync skips these
    # rows so an automated pull can never undo a decision somebody made
    # deliberately (it can still be forced, see
    # services/biometric_sync.py and the --force flag on
    # `manage.py sync_biometric_attendance`).
    times_locked = models.BooleanField(
        default=False,
        verbose_name="Punch times set manually",
        help_text="In/out time came from an Excel upload or an approved correction, "
                   "not from the punch machine. The biometric sync leaves these alone.",
    )

    # Placed by the start-of-day job (services/biometric_sync.py
    # mark_day_start): the day began and this person had no punch yet. A
    # punch later turns the row into Present/Late/Half Day by the usual
    # rules. Kept so the safety net can tell this placeholder from an
    # absence somebody actually recorded.
    auto_absent = models.BooleanField(
        default=False,
        verbose_name="Marked absent at start of day",
        help_text="Created as Absent when the day began; replaced by the real status once a punch arrives.",
    )

    class Meta:
        unique_together = [('employee', 'date')]
        indexes = [
            models.Index(fields=["employee", "date"]),
            models.Index(fields=["date"]),
        ]

    def __str__(self):
        return f"{self.employee.first_name} {self.employee.employee_code} - {self.date}"
    
    def get_grace_period_minutes(self):
        """Company-configured grace period (PayrollSettings.grace_period_minutes), defaulting to 15."""
        from django.apps import apps
        PayrollSettings = apps.get_model('website', 'PayrollSettings')
        try:
            ps = PayrollSettings.objects.filter(company=self.employee.company).first()
            return ps.grace_period_minutes if ps else 15
        except Exception:
            return 15

    def get_full_day_hours(self):
        """Company-configured full working day (PayrollSettings.
        full_day_hours), defaulting to 9."""
        from django.apps import apps
        PayrollSettings = apps.get_model('website', 'PayrollSettings')
        try:
            ps = PayrollSettings.objects.filter(company=self.employee.company).first()
            return Decimal(str(ps.full_day_hours)) if ps else Decimal("9.0")
        except Exception:
            return Decimal("9.0")

    def calculate_lateness(self, grace_period_minutes=None, full_day_hours=None):
        """
        Flexible/floating shift: duty is expected to run a full day's worth
        of hours from the actual check-in time (with a 9-hour day: in at
        10:00 -> out by 19:00; in at 09:00 -> out by 18:00). Returns how many
        minutes short of that mark the employee left, or 0 if they met it or
        fell within the grace period.

        Both the duty length and the grace period come from PayrollSettings;
        callers already holding those values pass them in to avoid re-querying.
        """
        if not self.in_time or not self.out_time:
            return 0

        in_dt = datetime.datetime.combine(self.date, self.in_time)
        out_dt = datetime.datetime.combine(self.date, self.out_time)
        if out_dt <= in_dt:
            out_dt += datetime.timedelta(days=1)

        if full_day_hours is None:
            full_day_hours = self.get_full_day_hours()

        expected_out_dt = in_dt + datetime.timedelta(hours=float(full_day_hours))

        if grace_period_minutes is None:
            grace_period_minutes = self.get_grace_period_minutes()

        shortfall = (expected_out_dt - out_dt).total_seconds() / 60

        return int(shortfall) if shortfall > grace_period_minutes else 0

    def get_worked_minutes(self):
        """Total minutes actually worked (out_time - in_time, handling
        overnight shifts), or None if either time is missing."""
        if not self.in_time or not self.out_time:
            return None
        in_dt = datetime.datetime.combine(self.date, self.in_time)
        out_dt = datetime.datetime.combine(self.date, self.out_time)
        if out_dt <= in_dt:
            out_dt += datetime.timedelta(days=1)
        return int((out_dt - in_dt).total_seconds() // 60)

    def get_worked_duration_display(self):
        """Human-readable worked duration, e.g. '8h 10m'. Empty string if
        either time is missing."""
        total_minutes = self.get_worked_minutes()
        if total_minutes is None:
            return ""
        hours, minutes = divmod(total_minutes, 60)
        return f"{hours}h {minutes}m"

    @property
    def working_hours(self):
        """Numeric hours worked (e.g. 8.17), or None if either time is
        missing."""
        total_minutes = self.get_worked_minutes()
        if total_minutes is None:
            return None
        return round(total_minutes / 60, 2)

    @property
    def working_hours_display(self):
        """Worked duration as 'H:MM' (clock style), e.g. 8h30m -> '8:30'.
        Empty string if either time is missing."""
        total_minutes = self.get_worked_minutes()
        if total_minutes is None:
            return ""
        hours, minutes = divmod(total_minutes, 60)
        return f"{hours}:{minutes:02d}"


    def get_applicable_holiday(self, branch):
        '''Get the first holiday on this date that applies to the given
        branch AND to this attendance record's employee (religious/optional
        holidays like Eid or Ganesh Chaturthi may be scoped to only the
        employees HR manually selected).'''
        from django.apps import apps
        PayrollSettings = apps.get_model('website', 'PayrollSettings')

        try:
            _company = branch.company if hasattr(branch, 'company') else None
            ps = PayrollSettings.objects.filter(company=_company).first() if _company else None
            branch_specific = getattr(ps, 'branch_specific_holidays', True) if ps else True
        except Exception:
            branch_specific = True

        holidays = _rule_lookup(("holidays", self.date), lambda: list(
            Holiday.objects.filter(holiday_date=self.date, is_active=True)
            .select_related('holiday_calendar__branch').prefetch_related('branches')
        ))
        for holiday in holidays:
            if not branch_specific or holiday.is_applicable_to_branch(branch):
                if holiday.is_applicable_to_employee(self.employee):
                    return holiday
        return None

    def get_half_day_scenario(self, branch):
        '''The half-day scenario in force for this employee on this date.

        A scenario stored with branch=NULL is the "All Branches" option on
        the holiday calendar (see add_half_day_scenario, and the two partial
        unique constraints on HalfDayScenario that treat NULL as its own
        scope), so it applies to everybody -- including an employee who has
        no branch of their own. Matching only `branch=branch` meant an
        all-branches scenario reached nobody at all.

        A scenario for this specific branch wins over an all-branches one on
        the same day; `branch` sorts non-NULL first with nulls_last.'''
        branch_pk = branch.pk if branch is not None else None
        return _rule_lookup(("half-day", branch_pk, self.date), lambda: HalfDayScenario.objects.filter(
            models.Q(branch=branch) | models.Q(branch__isnull=True),
            scenario_date=self.date,
            is_approved=True,
        ).order_by(models.F("branch").asc(nulls_last=True)).first())
    
    def calculate_status(self):
            """
            Calculate attendance status with branch-aware holidays and half-days
            """
            # Manager manually overrode status/count (e.g. forgiving a late day
            # at payroll time) — preserve it instead of recomputing.
            if self.status_overridden:
                return

            # STEP 0: Check if weekend — respects PayrollSettings.weekend_days,
            # unless this employee has their own weekly-off day set (e.g. a
            # night-shift employee whose off day is Saturday instead of the
            # company's usual Sunday), which takes priority.
            try:
                ps = _rule_lookup(("settings", self.employee.company_id), lambda: PayrollSettings.objects.filter(
                    company=self.employee.company).first())
            except Exception:
                ps = None

            # Roster first, then the employee's own day, then the company
            # rule -- see week_off_weekdays().
            specific_off = week_off_weekdays(self.employee, self.date)
            if specific_off is not None:
                is_weekend = (self.date.weekday() in specific_off)
            else:
                if ps is not None:
                    sunday_only = ps.weekend_days == 'sun'
                else:
                    # No company (or no settings for it): follow the
                    # companies' rule when they all agree on one.
                    rules = _rule_lookup(("weekend-rules",), lambda: set(
                        PayrollSettings.objects.values_list('weekend_days', flat=True)))
                    sunday_only = rules == {'sun'}
                is_weekend = (self.date.weekday() == 6) if sunday_only else (self.date.weekday() >= 5)
            if is_weekend:
                self.status = "Weekend"
                self.count = Decimal("0.00")
                self.late = 0
                return
            
            # Get employee's branch. It is nullable, and both lookups below
            # handle None deliberately -- an all-branches half-day scenario
            # (branch=NULL) and a national holiday
            # (is_applicable_to_branch returns True regardless) apply to an
            # employee with no branch just as much as to anyone else. These
            # two steps used to sit inside `if branch:`, so a branchless
            # employee was credited Absent on a national holiday.
            branch = self.employee.branch

            # STEP 1: Check for half-day scenario (this branch, or all branches)
            half_day = self.get_half_day_scenario(branch)
            if half_day:
                self.is_half_day = True
                self.half_day_scenario = half_day
                self.status = "Present (Half-Day)"
                self.count = half_day.credit_count
                self.late = 0
                return

            # STEP 2: Check for holiday (branch-aware)
            holiday = self.get_applicable_holiday(branch)
            if holiday:
                self.is_holiday = True
                self.holiday = holiday
                self.status = "Holiday"
                self.count = Decimal("1.00")
                self.late = 0
                return
            
            # STEP 3: Normal attendance calculation (EXISTING CODE - DON'T CHANGE)
            # If no in_time or out_time, mark as Absent. Also treat
            # in_time == out_time == midnight (00:00:00) as "no punch
            # recorded" -- this app's attendance source files use 00:00/00:00
            # to mark an absent employee, but datetime.time(0, 0) is truthy
            # in Python, so it doesn't get caught by the blank check above,
            # and the overnight-shift adjustment below would otherwise turn
            # it into a ~24-hour "Present" shift. Catching it here (not just
            # at upload-parse time) also fixes already-stored bad rows the
            # moment attendance is recalculated, without needing a data
            # migration.
            midnight = datetime.time(0, 0, 0)

            # The working day isn't over yet and the employee has punched
            # in: show Present. The out-time so far is just the latest punch
            # (or nothing), so judging hours now would call everyone Absent
            # or Half Day until they leave. finalize_finished_days() (hourly,
            # services/biometric_sync.py) recalculates the row from the real
            # hours once the day is over.
            if attendance_day_in_progress(self.date, self.in_time, self.out_time):
                self.status = "Present"
                self.count = Decimal("1.00")
                self.late = 0
                return

            if not self.in_time or not self.out_time or (self.in_time == midnight and self.out_time == midnight):
                self.status = "Absent"
                self.count = Decimal("0.00")
                self.late = 0
                return
            
            # Build datetime objects
            in_dt = datetime.datetime.combine(self.date, self.in_time)
            out_dt = datetime.datetime.combine(self.date, self.out_time)
            
            # Handle overnight shifts (if out_time is before in_time, add a day)
            if out_dt <= in_dt:
                out_dt += datetime.timedelta(days=1)
            
            # Calculate total hours worked
            worked_hours = Decimal((out_dt - in_dt).total_seconds()) / Decimal("3600")

            # Flexible/floating duty: expected checkout = check-in + 9 hours,
            # regardless of any fixed shift start time. Company-configured
            # grace period (PayrollSettings.grace_period_minutes) covers
            # falling short of that 9-hour mark.
            grace_period_minutes = ps.grace_period_minutes if ps else 15
            grace_hours = Decimal(grace_period_minutes) / Decimal("60")

            # Every threshold below is company policy, configured on
            # PayrollSettings (Settings -> Attendance Rules). The fallbacks
            # are the values these rules were hardcoded to before they
            # became configurable: a 9-hour day with 70% / 50% cut-offs.
            expected_hours = Decimal(str(ps.full_day_hours)) if ps else Decimal("9.00")
            late_present_min = Decimal(str(ps.late_present_min_hours)) if ps else Decimal("6.30")
            half_day_min = Decimal(str(ps.half_day_min_hours)) if ps else Decimal("4.50")
            half_day_credit = Decimal(str(ps.half_day_count)) if ps else Decimal("0.50")

            self.late = self.calculate_lateness(grace_period_minutes, expected_hours)

            # Apply rules based on hours worked
            if worked_hours >= expected_hours - grace_hours:
                # Worked a full day, or fell short only within the grace period
                self.status = "Present"
                self.count = Decimal("1.00")

            elif worked_hours >= late_present_min:
                # Short of a full day beyond the grace period, but enough to
                # still be credited a whole day
                self.status = "Late Present"
                self.count = Decimal("1.00")

            elif worked_hours >= half_day_min:
                self.status = "Half Day"
                self.count = half_day_credit

            else:
                self.status = "Absent"
                self.count = Decimal("0.00")

    def save(self, *args, **kwargs):
        # Always calculate status before saving
        self.calculate_status()
        super().save(*args, **kwargs)


# Alternative version with configurable hours
class AttendanceConfigurable(models.Model):
    """
    Version with configurable working hours
    You can set REQUIRED_WORK_HOURS in settings.py
    """
    employee = models.ForeignKey("Employee", on_delete=models.CASCADE)
    date = models.DateField(default=now)
    in_time = models.TimeField(null=True, blank=True)
    out_time = models.TimeField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=[
            ("Present", "Present"),
            ("Late Present", "Late Present"),
            ("Half Day", "Half Day"),
            ("Absent", "Absent"),
        ],
        default="Absent"
    )
    count = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    late = models.IntegerField(default=0)
    
    class Meta:
        indexes = [
            models.Index(fields=["employee", "date"]),
            models.Index(fields=["date"]),
        ]
    
    def __str__(self):
        return f"{self.employee.first_name} {self.employee.employee_code} - {self.date}"
    
    def calculate_lateness(self):
        """Calculate lateness based on shift start time"""
        if not self.in_time:
            return 0
        
        shift_start = self.employee.shift_start_time
        if not shift_start:
            return 0
        
        in_dt = datetime.datetime.combine(self.date, self.in_time)
        shift_dt = datetime.datetime.combine(self.date, shift_start)
        
        lateness = (in_dt - shift_dt).total_seconds() // 60
        grace = getattr(settings, "GRACE_PERIOD_MINUTES", 15)
        
        return int(lateness) if lateness > grace else 0
    
    def calculate_status(self):
        """
        Calculate status based on configurable working hours
        Set REQUIRED_WORK_HOURS in settings.py (default: 9)
        """
        if not self.in_time or not self.out_time:
            self.status = "Absent"
            self.count = Decimal("0.00")
            self.late = 0
            return
        
        # Build datetime
        in_dt = datetime.datetime.combine(self.date, self.in_time)
        out_dt = datetime.datetime.combine(self.date, self.out_time)
        
        # Handle overnight shifts
        if out_dt <= in_dt:
            out_dt += datetime.timedelta(days=1)
        
        # Calculate hours worked
        worked_hours = Decimal((out_dt - in_dt).total_seconds()) / Decimal("3600")
        
        # Get required hours from settings (default 9)
        required_hours = Decimal(str(getattr(settings, "REQUIRED_WORK_HOURS", 9)))
        
        # Calculate lateness
        self.late = self.calculate_lateness()
        
        # Apply rules
        if worked_hours >= required_hours:
            self.status = "Present" if self.late == 0 else "Late Present"
            self.count = Decimal("1.00")
        elif worked_hours >= required_hours * Decimal("0.7"):
            self.status = "Late Present"
            self.count = Decimal("1.00")
        elif worked_hours >= required_hours * Decimal("0.5"):
            self.status = "Half Day"
            self.count = Decimal("0.50")
        else:
            self.status = "Absent"
            self.count = Decimal("0.00")
    
    def save(self, *args, **kwargs):
        self.calculate_status()
        super().save(*args, **kwargs)





class AttendanceUpload(models.Model):
    file = models.FileField(upload_to="attendance_uploads/")
    total_rows = models.IntegerField(default=0)
    processed_rows = models.IntegerField(default=0)
    created_count = models.IntegerField(default=0)
    updated_count = models.IntegerField(default=0)
    skipped_count = models.IntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=20,
        choices=[
            ("processing", "Processing"),
            ("completed", "Completed"),
            ("failed", "Failed"),
        ],
        default="processing"
    )
    created_at = models.DateTimeField(auto_now_add=True)


class EmployeeImportUpload(models.Model):
    """Tracks a bulk employee Excel import processed in chunks (see
    import_employees_init/import_employees_chunk in website/views.py), the
    same init+chunk shape AttendanceUpload uses -- so a large file is never
    handled inside one long-running request, and the frontend can show a
    real percentage instead of an indeterminate spinner."""
    file = models.FileField(upload_to="employee_imports/")
    total_rows = models.IntegerField(default=0)
    processed_rows = models.IntegerField(default=0)
    created_count = models.IntegerField(default=0)
    skipped_count = models.IntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    # Rows that WERE created but had a field (currently: shift start/end
    # time) that couldn't be understood and was left blank -- same shape as
    # `errors`, kept separate so the UI can say "these still imported" and
    # not lump them in with the rows that were skipped entirely.
    warnings = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=20,
        choices=[
            ("processing", "Processing"),
            ("completed", "Completed"),
            ("failed", "Failed"),
        ],
        default="processing"
    )
    created_at = models.DateTimeField(auto_now_add=True)


class SalaryUpload(models.Model):
    """Tracks a bulk salary-structure Excel import by the SHA-256 of its
    content, so re-uploading the exact same file after a dropped connection
    resumes instead of re-processing (and duplicating history for) employees
    already applied by an earlier attempt. See import_salary_excel in
    website/views.py."""
    file_hash = models.CharField(max_length=64, db_index=True)
    file_name = models.CharField(max_length=255, blank=True)
    total_rows = models.IntegerField(default=0)
    # employee_codes successfully applied so far for this exact file's
    # content -- the resume/dedupe key.
    processed_employee_codes = models.JSONField(default=list, blank=True)
    created_count = models.IntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=20,
        choices=[
            ("processing", "Processing"),
            ("completed", "Completed"),
            ("failed", "Failed"),
        ],
        default="processing"
    )
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ShiftAssignment(models.Model):
    """
    A roster entry: which shift an employee is on for a given date range
    (e.g. "Night Shift, 22:00-07:00, 1 Aug - 7 Aug" for a rotating employee).

    This is purely for HR to plan/track who's on which shift — the actual
    attendance status calculation (Attendance.calculate_status()) is already
    flexible/check-in-time-based and does not depend on this model at all.
    """
    employee = models.ForeignKey('Employee', on_delete=models.CASCADE, related_name='shift_assignments')
    shift_name = models.CharField(max_length=100, help_text="e.g. Day Shift, Night Shift")
    start_date = models.DateField()
    end_date = models.DateField()
    shift_start_time = models.TimeField(null=True, blank=True, help_text="Optional, for reference only")
    shift_end_time = models.TimeField(null=True, blank=True, help_text="Optional, for reference only")
    is_night_shift = models.BooleanField(
        default=False,
        verbose_name="Night shift (crosses midnight)",
        help_text="Tick when this rostered shift runs past midnight. The biometric "
                   "sync then takes the day's in-time from its LAST punch and the "
                   "out-time from the NEXT day's first punch. Without this the sync "
                   "can only guess from the timings or the shift name, which misses "
                   "an entry called e.g. 'B Shift' with no timings filled in.",
    )
    week_off_day = models.IntegerField(
        null=True, blank=True,
        choices=[(0, 'Monday'), (1, 'Tuesday'), (2, 'Wednesday'), (3, 'Thursday'),
                 (4, 'Friday'), (5, 'Saturday'), (6, 'Sunday')],
        verbose_name="Weekly Off Day",
        help_text="The weekly off for these dates. A rotating crew's off day moves "
                   "with the shift, which a standing tick on the employee cannot "
                   "express. Leave blank to use the employee's own weekly off, or "
                   "the company default.",
    )
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    # Cleared out of the active roster because its dates are in the past, not
    # because anybody decided it was wrong. The distinction matters: a
    # manually archived entry is a soft delete and the biometric sync ignores
    # it, while this one is still the true record of what the roster said for
    # those dates, so the sync keeps honouring it. Without the distinction,
    # tidying the roster would silently recompute old night shifts as days
    # the next time anything rebuilt them.
    auto_archived = models.BooleanField(
        default=False,
        verbose_name="Archived automatically (dates passed)",
        help_text="Set by the nightly tidy-up for rotations whose end date has gone by. "
                   "Still used when recalculating attendance for those dates.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-start_date']
        indexes = [
            models.Index(fields=['employee', 'start_date', 'end_date']),
        ]

    def __str__(self):
        return f"{self.employee} - {self.shift_name} ({self.start_date} to {self.end_date})"

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError("End date cannot be before start date.")
        if self.employee_id and self.start_date and self.end_date:
            overlapping = ShiftAssignment.objects.filter(
                employee_id=self.employee_id,
                start_date__lte=self.end_date,
                end_date__gte=self.start_date,
                is_active=True,
            ).exclude(pk=self.pk)
            if overlapping.exists():
                raise ValidationError(
                    f"{self.employee} already has a shift assignment overlapping this date range."
                )


class AttendanceCorrectionRequest(models.Model):
    attendance = models.ForeignKey(Attendance, on_delete=models.CASCADE, related_name="correction_requests")
    # requested_by = models.ForeignKey(Employee, on_delete=models.CASCADE)  # The employee requesting the change
    old_in_time = models.TimeField(null=True, blank=True)
    old_out_time = models.TimeField(null=True, blank=True)
    new_in_time = models.TimeField(null=True, blank=True)
    new_out_time = models.TimeField(null=True, blank=True)

    reason = models.TextField()
    rejection_reason = models.TextField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=[("Pending", "Pending"), ("Approved", "Approved"), ("Rejected", "Rejected")],
        default="Pending",
    )
    # reviewed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="approvals")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # ── Minutes of Meeting ────────────────────────────────────────────
    # A correction can optionally be raised as a Minutes of Meeting: the
    # employee was on a call rather than at their desk, so they record when
    # the call ran and attach the minutes as evidence. Purely additive --
    # leaving is_mom off gives the ordinary correction request.
    is_mom = models.BooleanField(
        default=False, verbose_name="Minutes of Meeting",
        help_text="Raised as a Minutes of Meeting, with call timings and the minutes attached.",
    )
    meeting_in_time = models.TimeField(null=True, blank=True, verbose_name="Meeting In-Call Time")
    meeting_out_time = models.TimeField(null=True, blank=True, verbose_name="Meeting Out-Call Time")
    mom_attachment = models.FileField(
        upload_to="attendance_corrections/mom/", null=True, blank=True,
        verbose_name="Minutes of Meeting Attachment",
    )

    APPROVED_STATUS_CHOICES = [
        ("Present", "Full Day (Present)"),
        ("Late Present", "Late Present"),
        ("Half Day", "Half Day"),
        ("Absent", "Absent"),
    ]
    approved_status = models.CharField(
        max_length=20,
        choices=APPROVED_STATUS_CHOICES,
        null=True,
        blank=True,
        help_text="Status the approver explicitly granted when approving. Blank means the "
                  "status was derived automatically from the corrected in/out times.",
    )

    @property
    def meeting_duration_display(self):
        """Call length as 'Hh Mm', or empty when this isn't a MoM request or
        either timing is missing."""
        if not (self.is_mom and self.meeting_in_time and self.meeting_out_time):
            return ""
        start = datetime.datetime.combine(datetime.date.today(), self.meeting_in_time)
        end = datetime.datetime.combine(datetime.date.today(), self.meeting_out_time)
        if end <= start:  # call ran past midnight
            end += datetime.timedelta(days=1)
        hours, minutes = divmod(int((end - start).total_seconds() // 60), 60)
        return f"{hours}h {minutes}m"

    @property
    def times_unchanged(self):
        """True when the request doesn't actually change any punch time --
        i.e. the employee raised it to explain the day (e.g. 'I was late for
        a medical reason') rather than to fix a wrong punch. Approving one of
        these has no effect unless the approver explicitly grants a status."""
        return (
            self.new_in_time == self.old_in_time
            and self.new_out_time == self.old_out_time
        )

    def __str__(self):
        return f"Correction Request {self.id} - {self.status}"


# ============================================
# Biometric (eSSL / eTimeTrackLite) attendance sync
# ============================================

class BiometricPunch(models.Model):
    """One raw punch read off the eSSL eTimeTrackLite database (its
    dbo.DeviceLogs table, one row per finger/card read).

    Kept as the device recorded it -- a local wall-clock date and time, not
    an aware datetime -- because that is exactly what Attendance.in_time and
    Attendance.out_time are, so the sync never has to convert between zones
    and can never shift a 23:50 punch onto the wrong day.

    Punches are stored even when no employee matches the device's user ID
    (`employee` stays NULL): the punch is real, only the code mapping is
    missing, and the Biometric Sync page lists those so HR can fill in the
    employee's code and have the next run pick them up.
    """
    device_user_id = models.CharField(max_length=50, help_text="DeviceLogs.UserId on the eSSL side")
    employee_code = models.CharField(max_length=50, blank=True, help_text="eSSL Employees.EmployeeCode, when the agent could resolve it")
    employee_name = models.CharField(max_length=255, blank=True)
    employee = models.ForeignKey(
        "Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="biometric_punches",
    )
    punch_date = models.DateField()
    punch_time = models.TimeField()
    device_id = models.IntegerField(null=True, blank=True)
    direction = models.CharField(max_length=32, blank=True, help_text="DeviceLogs.Direction / AttDirection, when the device reports one")
    source_log_id = models.BigIntegerField(null=True, blank=True, help_text="DeviceLogs.DeviceLogId, for tracing a punch back to eSSL")
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # The device's own identity for a punch: who, on what day, at what
        # second. Re-sending an overlapping window (which every run does,
        # deliberately) therefore stores nothing twice.
        unique_together = [("device_user_id", "punch_date", "punch_time")]
        indexes = [
            models.Index(fields=["employee", "punch_date"]),
            models.Index(fields=["punch_date"]),
            models.Index(fields=["device_user_id", "punch_date"]),
        ]
        ordering = ["punch_date", "punch_time"]

    def __str__(self):
        who = self.employee_code or self.device_user_id
        return f"{who} @ {self.punch_date} {self.punch_time}"


class BiometricSyncRun(models.Model):
    """One attempt at pulling punches in and rebuilding attendance from
    them -- whether it came from the Windows agent, the scheduled Celery
    task, the management command or the Biometric Sync page's button.
    Keeps the Biometric Sync page honest about whether the automation is
    actually running, which a silent cron job otherwise can't show."""

    SOURCE_AGENT = "agent"
    SOURCE_SCHEDULED = "scheduled"
    SOURCE_MANUAL = "manual"
    SOURCE_COMMAND = "command"
    SOURCE_CHOICES = [
        (SOURCE_AGENT, "Windows agent push"),
        (SOURCE_SCHEDULED, "Scheduled task"),
        (SOURCE_MANUAL, "Manual (Biometric Sync page)"),
        (SOURCE_COMMAND, "Management command"),
    ]

    STATUS_RUNNING = "running"
    STATUS_SUCCESS = "success"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_RUNNING, "Running"),
        (STATUS_SUCCESS, "Success"),
        (STATUS_FAILED, "Failed"),
    ]

    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_AGENT)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_RUNNING)
    from_date = models.DateField(null=True, blank=True)
    to_date = models.DateField(null=True, blank=True)

    punches_received = models.IntegerField(default=0)
    punches_stored = models.IntegerField(default=0, help_text="New punches; the rest were already held from an earlier overlapping run.")
    punches_unmatched = models.IntegerField(default=0, help_text="Punches whose device user ID matched no employee.")
    attendance_created = models.IntegerField(default=0)
    attendance_updated = models.IntegerField(default=0)
    attendance_skipped = models.IntegerField(default=0, help_text="Days left alone: manual times, finalized payroll, or before joining.")

    message = models.TextField(blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["-started_at"])]

    def __str__(self):
        return f"{self.get_source_display()} {self.started_at:%d %b %Y %H:%M} - {self.status}"

    @property
    def duration_display(self):
        if not self.finished_at:
            return ""
        seconds = int((self.finished_at - self.started_at).total_seconds())
        if seconds < 60:
            return f"{seconds}s"
        minutes, seconds = divmod(seconds, 60)
        return f"{minutes}m {seconds}s"


# ============================================
# Roles & Permissions
# ============================================

class Feature(models.Model):
    """A logical page/module that can be gated per role (e.g. 'Payroll
    Processing', 'Leave Management'). `key` is the stable identifier used by
    the @feature_required decorator — never change it once seeded, since
    view code references it directly. `has_view`/`has_create`/`has_edit`/
    `has_approve` declare which action columns actually apply to this
    feature, so the permission matrix UI only renders checkboxes that mean
    something (e.g. Payroll has no 'Approve' concept).

    `create` is separate from `edit` so a role can be allowed to add
    records without being able to change existing ones — HR onboarding an
    employee or drafting a salary structure, where corrections stay with
    Admin."""
    key = models.SlugField(max_length=50, unique=True)
    name = models.CharField(max_length=100)
    category = models.CharField(
        max_length=100,
        help_text="UI grouping header only (e.g. 'Attendance & Scheduling'). Does not affect permission logic."
    )
    description = models.TextField(blank=True)

    has_view = models.BooleanField(default=True)
    has_create = models.BooleanField(default=False)
    has_edit = models.BooleanField(default=True)
    has_approve = models.BooleanField(default=False)
    has_download = models.BooleanField(default=False)

    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["category", "sort_order", "name"]

    def __str__(self):
        return self.name


class RoleFeaturePermission(models.Model):
    """One row per (role, feature): what a Django Group can
    View/Create/Edit/Approve for that feature. Enforcement lookup:
    RoleFeaturePermission.objects.filter(role__in=user.groups.all(), feature__key=key, can_<action>=True).exists()
    """
    role = models.ForeignKey(Group, on_delete=models.CASCADE, related_name="feature_permissions")
    feature = models.ForeignKey(Feature, on_delete=models.CASCADE, related_name="role_permissions")

    can_view = models.BooleanField(default=False)
    can_create = models.BooleanField(default=False)
    can_edit = models.BooleanField(default=False)
    can_approve = models.BooleanField(default=False)
    can_download = models.BooleanField(default=False)

    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        unique_together = ("role", "feature")

    def __str__(self):
        return f"{self.role.name} — {self.feature.name}"


# ============================================
# Announcements
# ============================================

class Announcement(models.Model):
    """A company-wide (or all-companies) notice, shown to every role in the
    notification bell and, for urgent ones, as a dashboard banner."""
    PRIORITY_NORMAL = "normal"
    PRIORITY_IMPORTANT = "important"
    PRIORITY_URGENT = "urgent"
    PRIORITY_CHOICES = [
        (PRIORITY_NORMAL, "Normal"),
        (PRIORITY_IMPORTANT, "Important"),
        (PRIORITY_URGENT, "Urgent"),
    ]

    company = models.ForeignKey(
        "Company", null=True, blank=True, on_delete=models.CASCADE, related_name="announcements",
        help_text="Leave blank to show this announcement to every company.",
    )
    title = models.CharField(max_length=200)
    body = models.TextField()
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default=PRIORITY_NORMAL)
    is_active = models.BooleanField(default=True)

    starts_at = models.DateTimeField(default=now)
    expires_at = models.DateTimeField(
        null=True, blank=True, help_text="Leave blank for an announcement that never expires on its own.",
    )

    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-starts_at", "-created_at"]

    def __str__(self):
        return self.title

    def is_visible_now(self):
        if not self.is_active:
            return False
        current = now()
        if self.starts_at and self.starts_at > current:
            return False
        if self.expires_at and self.expires_at < current:
            return False
        return True

    def is_visible_to_company(self, company):
        return self.company_id is None or self.company_id == getattr(company, "id", company)


class AnnouncementRead(models.Model):
    """Tracks which user has seen which announcement, for the notification
    bell's unread badge/state."""
    announcement = models.ForeignKey(Announcement, on_delete=models.CASCADE, related_name="reads")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="announcement_reads")
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("announcement", "user")


class PushNotificationPreference(models.Model):
    """Per-user browser notification choices."""
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="push_notification_preferences"
    )
    enabled = models.BooleanField(default=False)
    categories = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def category_enabled(self, category):
        return self.enabled and self.categories.get(category, True)


class PushSubscription(models.Model):
    """A Web Push endpoint registered by one browser/device."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="push_subscriptions")
    endpoint = models.URLField(max_length=2048, unique=True)
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    user_agent = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["user", "is_active"])]

    def __str__(self):
        return f"Push subscription for {self.user_id}"


class AuditLog(models.Model):
    """Immutable record of a curated set of sensitive actions (role/
    permission changes, salary edits, payroll finalization, employee
    record edits, leave/comp-off/attendance-correction approvals, new
    login creation) -- not a generic model-change log for everything.
    Written exclusively via website.services.audit.log_audit(), never
    created directly, so field-population rules stay in one place."""

    class Action(models.TextChoices):
        ROLE_CREATED = "role_created", "Role created"
        ROLE_RENAMED = "role_renamed", "Role renamed"
        ROLE_DELETED = "role_deleted", "Role deleted"
        ROLE_PERMISSIONS_UPDATED = "role_permissions_updated", "Role permissions updated"
        ROLE_ASSIGNED = "role_assigned", "Role assigned to employee"
        SALARY_CREATED = "salary_created", "Salary structure created"
        SALARY_UPDATED = "salary_updated", "Salary structure updated"
        PAYROLL_PAYMENT_RECORDED = "payroll_payment_recorded", "Salary payment date recorded"
        PAYROLL_FINALIZED = "payroll_finalized", "Payroll run finalized"
        EMPLOYEE_CREATED = "employee_created", "Employee record created"
        EMPLOYEE_UPDATED = "employee_updated", "Employee record updated"
        OFFBOARDING_CREATED = "offboarding_created", "Offboarding created"
        OFFBOARDING_UPDATED = "offboarding_updated", "Offboarding updated"
        OFFBOARDING_DELETED = "offboarding_deleted", "Offboarding deleted"
        LEAVE_APPROVED = "leave_approved", "Leave approved"
        LEAVE_REJECTED = "leave_rejected", "Leave rejected"
        COMPOFF_APPROVED = "compoff_approved", "Comp-off approved"
        COMPOFF_REJECTED = "compoff_rejected", "Comp-off rejected"
        CORRECTION_APPROVED = "correction_approved", "Attendance correction approved"
        CORRECTION_REJECTED = "correction_rejected", "Attendance correction rejected"
        USER_ACCOUNT_CREATED = "user_account_created", "User account created"
        USER_PASSWORD_RESET = "user_password_reset", "Login password reset by an administrator"
        RECORD_CREATED = "record_created", "Record created"
        RECORD_UPDATED = "record_updated", "Record updated"
        RECORD_ARCHIVED = "record_archived", "Record archived"
        RECORD_RESTORED = "record_restored", "Record restored"
        EMPLOYEE_ARCHIVED = "employee_archived", "Employee archived"
        EMPLOYEE_RESTORED = "employee_restored", "Employee restored"
        OFFBOARDING_ARCHIVED = "offboarding_archived", "Offboarding archived"
        OFFBOARDING_RESTORED = "offboarding_restored", "Offboarding restored"
        ADVANCE_UPDATED = "advance_updated", "Advance updated"
        ADVANCE_DELETED = "advance_deleted", "Advance deleted"
        EMPLOYEE_CHANGE_REQUESTED = "employee_change_requested", "Employee change requested"
        EMPLOYEE_CHANGE_APPROVED = "employee_change_approved", "Employee change approved"
        EMPLOYEE_CHANGE_REJECTED = "employee_change_rejected", "Employee change rejected"

    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs")
    action = models.CharField(max_length=40, choices=Action.choices, db_index=True)
    # e.g. "Employee", "SalaryMaster", "Group", "PayrollRun" -- the model
    # class name of whatever the action was performed on.
    target_type = models.CharField(max_length=50)
    target_id = models.PositiveIntegerField(null=True, blank=True)
    # Human-readable label captured at write time so it still means
    # something after the target row itself is later renamed or deleted.
    target_repr = models.CharField(max_length=200)
    # Direct shortcut (not routed through target_type/target_id) so an
    # employee's History tab is a single filter -- most audited actions
    # relate to one employee; role/permission events leave this null.
    employee = models.ForeignKey("Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs")
    company = models.ForeignKey("Company", null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs")
    summary = models.CharField(max_length=500)
    # {field: {"old": ..., "new": ...}} for update actions; empty for pure
    # creates or actions where a before/after diff doesn't apply.
    changes = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["target_type", "target_id"])]

    def __str__(self):
        return f"{self.get_action_display()} — {self.target_repr}"



# ============================================
# Field Duty
# ============================================

def field_duty_selfie_path(instance, filename):
    """Random name, under a per-employee folder.

    Random because MEDIA is served by nginx straight off disk unless
    MEDIA_ACCEL_REDIRECT is set (DEPLOYMENT.md, tracker D-23), so a
    guessable path would be a photograph of an employee's face published to
    anyone who could guess it. Same reasoning as employee_photo_path.
    """
    import uuid
    ext = os.path.splitext(filename)[1].lower() or ".jpg"
    folder = instance.employee_id or "unknown"
    return f"field_duty/selfies/{folder}/{uuid.uuid4().hex}{ext}"


def field_duty_report_path(instance, filename):
    import uuid
    ext = os.path.splitext(filename)[1].lower()
    return f"field_duty/reports/{uuid.uuid4().hex}{ext}"


class FieldDuty(models.Model):
    """One trip out of the office, from leaving to coming back.

    The same two buttons for everybody -- a salesperson's client meeting, an
    engineer's site visit and a delivery round are the same shape of record:
    start somewhere, end somewhere, with the time, the place and a photo of
    who it was captured at both ends. Only the `activity` differs, and the
    only thing it changes is whether the duty needs a written report before
    it counts as finished (see REPORT_REQUIRED_ACTIVITIES).

    Why the photo and the coordinates live on the row rather than being
    derived: they are evidence about a moment, and the moment is gone. A
    duty is never back-dated and never edited -- `started_at` and `ended_at`
    are set by the server from its own clock, not from anything the browser
    sends, so neither can be moved by replaying a request with a different
    body.

    The attendance side is deliberately one-directional: a field duty may
    *fill in* a missing punch for the day (see
    website/services/field_duty.py), never overwrite one that already
    exists. Somebody who punched in at the office and then went out keeps
    their real in-time.
    """

    class Activity(models.TextChoices):
        MEETING = "Meeting", "Client Meeting"
        SITE_VISIT = "Site Visit", "Site / Field Visit"
        DELIVERY = "Delivery", "Delivery"
        OTHER = "Other", "Other Field Work"

    # Activities that are not finished when the employee gets back: a
    # meeting is only closed once its minutes are in. Everything else
    # completes on End Field Duty.
    REPORT_REQUIRED_ACTIVITIES = (Activity.MEETING,)

    # What the required report is called, per activity, so the employee is
    # asked for the thing they actually have to produce.
    REPORT_LABELS = {Activity.MEETING: "Minutes of Meeting"}
    DEFAULT_REPORT_LABEL = "Field Report"

    class Status(models.TextChoices):
        IN_PROGRESS = "In Progress", "In Progress"
        PENDING_REPORT = "Pending Report", "Pending Report"
        COMPLETED = "Completed", "Completed"

    employee = models.ForeignKey(
        "Employee", on_delete=models.CASCADE, related_name="field_duties",
    )
    activity = models.CharField(
        max_length=20, choices=Activity.choices, default=Activity.OTHER,
        verbose_name="Activity",
    )
    # Who or where: the client, the site, the delivery destination. Free
    # text on purpose -- this app has no customer master to point at.
    purpose = models.CharField(
        max_length=255, blank=True, verbose_name="Client / Site / Destination",
    )
    notes = models.TextField(blank=True, verbose_name="Notes")

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.IN_PROGRESS, db_index=True,
    )

    # The day the duty belongs to, taken from started_at in the project's
    # timezone. Stored rather than derived so the attendance join and the
    # date filters are one indexed column instead of a timezone conversion
    # in SQL.
    duty_date = models.DateField(db_index=True)

    started_at = models.DateTimeField()
    start_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    start_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    # How far off the browser thinks the fix might be, in metres. Worth
    # keeping: a 2 km accuracy radius means the coordinates came from a
    # network lookup, not from GPS, and should not be read as a location.
    start_accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    start_selfie = models.ImageField(upload_to=field_duty_selfie_path)

    ended_at = models.DateTimeField(null=True, blank=True)
    end_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    end_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    end_accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    end_selfie = models.ImageField(upload_to=field_duty_selfie_path, null=True, blank=True)

    report = models.FileField(
        upload_to=field_duty_report_path, null=True, blank=True,
        verbose_name="Minutes of Meeting / Field Report",
    )
    report_notes = models.TextField(blank=True, verbose_name="Report Notes")
    report_uploaded_at = models.DateTimeField(null=True, blank=True)

    # Whether this duty is what put the day's in/out time on the attendance
    # row. Recorded so the attendance page can say where a time came from,
    # and so applying a duty twice cannot double-count.
    filled_attendance_in = models.BooleanField(default=False)
    filled_attendance_out = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-started_at"]
        verbose_name = "Field Duty"
        verbose_name_plural = "Field Duties"
        indexes = [
            models.Index(fields=["employee", "duty_date"]),
            models.Index(fields=["duty_date", "status"]),
        ]
        constraints = [
            # One open duty per employee at a time. A partial unique index:
            # ended_at IS NULL is the definition of "still out", so the
            # database itself refuses a second Start Field Duty even if two
            # taps land at the same moment.
            models.UniqueConstraint(
                fields=["employee"],
                condition=models.Q(ended_at__isnull=True),
                name="one_open_field_duty_per_employee",
            ),
        ]

    def __str__(self):
        return f"{self.employee} - {self.get_activity_display()} on {self.duty_date}"

    # -- State ---------------------------------------------------------

    @property
    def is_open(self):
        """Still out: started and not yet ended."""
        return self.ended_at is None

    @property
    def needs_report(self):
        """True when this activity cannot complete without a report."""
        return self.activity in self.REPORT_REQUIRED_ACTIVITIES

    @property
    def report_label(self):
        return self.REPORT_LABELS.get(self.activity, self.DEFAULT_REPORT_LABEL)

    @property
    def has_report(self):
        return bool(self.report)

    def resolved_status(self):
        """The status the current field values imply.

        Single place that decides, so `status` can never disagree with the
        row it is stored on -- it is recomputed on every save rather than
        set by whichever view happened to touch the record.
        """
        if self.ended_at is None:
            return self.Status.IN_PROGRESS
        if self.needs_report and not self.has_report:
            return self.Status.PENDING_REPORT
        return self.Status.COMPLETED

    @property
    def duration(self):
        """How long the duty ran, or None while it is still open."""
        if self.ended_at is None or self.started_at is None:
            return None
        return self.ended_at - self.started_at

    @property
    def duration_display(self):
        """'2h 35m', or '' while the duty is open."""
        span = self.duration
        if span is None:
            return ""
        hours, minutes = divmod(int(span.total_seconds() // 60), 60)
        return f"{hours}h {minutes}m"

    # -- Location ------------------------------------------------------

    @staticmethod
    def _map_url(latitude, longitude):
        if latitude is None or longitude is None:
            return ""
        return f"https://www.google.com/maps?q={latitude},{longitude}"

    @property
    def start_map_url(self):
        return self._map_url(self.start_latitude, self.start_longitude)

    @property
    def end_map_url(self):
        return self._map_url(self.end_latitude, self.end_longitude)

    def save(self, *args, **kwargs):
        # duty_date and status are both derived. Deriving them here means no
        # caller can store a duty whose date disagrees with its start time,
        # or whose status disagrees with its own fields.
        if self.started_at and not self.duty_date:
            self.duty_date = timezone.localtime(self.started_at).date()
        self.status = self.resolved_status()
        super().save(*args, **kwargs)


class CelebrationWish(models.Model):
    sender = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="wishes_sent")
    recipient = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="wishes_received")
    occasion = models.CharField(max_length=12, choices=[("birthday", "Birthday"), ("anniversary", "Work anniversary")])
    event_date = models.DateField()
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["sender", "recipient", "occasion", "event_date"], name="unique_employee_celebration_wish",
        )]


class CalendarEntry(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    day = models.DateField()
    kind = models.CharField(max_length=4, choices=[("note", "Note"), ("task", "To-do")])
    text = models.CharField(max_length=240)
    completed = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["owner", "day"])]
        ordering = ["day", "pk"]
