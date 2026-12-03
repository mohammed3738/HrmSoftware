from django import forms
from .models import *
from django.forms import inlineformset_factory,DateInput
from django.db.models import Q


# class EmployeeForm(forms.ModelForm):
#     class Meta:
#         model = Employee
#         fields = [
#             # Personal Details
#             'salutation','branch', 'company','first_name', 'middle_name', 'last_name', 'father_name', 
#             'gender', 'blood_group', 'date_of_birth', 'place_of_birth', 'personal_email', 
#             'present_address', 'permanent_address', 'personal_mobile', 'date_of_marriage',
#             #status
#             'status',
#             # ZCPL Office Details
#             'employee_code', 'designation', 'department', 'date_of_joining', 
#             'date_of_confirmation', 'location', 'payroll_of', 'shift',

#             # Statutory Details
#             'pan_no', 'aadhar_no', 'voter_id', 'passport', 'uan_no', 'pf_no', 'esic_no',

#             # Banking Details
#             'name_as_per_bank', 'salary_account_number', 'ifsc_code',
           

#             # Emergency Contact Details
#             'emergency_contact_name1', 'emergency_contact_relation1', 'emergency_contact_mobile1',
#             'emergency_contact_name2', 'emergency_contact_relation2', 'emergency_contact_mobile2'
#         ]



# PreviousEmploymentFormSet = inlineformset_factory(
#     Employee,
#     PreviousEmployment,
#     fields=['employer_name', 'from_date', 'to_date', 'last_ctc'],
#     widgets={
#         'from_date': DateInput(attrs={'type': 'date'}),
#         'to_date': DateInput(attrs={'type': 'date'}),
#     },

#     extra=1,  # Number of empty forms displayed
#     can_delete=True  # Allow deleting previous entries
# )

class FastSelect(forms.Select):
    """A <select> rendered straight to HTML. Django's Select renders every
    <option> through a template, which for the 1,000-employee Reporting
    Person / Manager dropdowns took ~0.3 s on every employee-list load."""

    def render(self, name, value, attrs=None, renderer=None):
        from django.forms.utils import flatatt
        from django.utils.html import escape
        from django.utils.safestring import mark_safe

        final_attrs = self.build_attrs(self.attrs, attrs)
        final_attrs["name"] = name
        values = value if isinstance(value, (list, tuple)) else [value]
        selected = {str(v) for v in values if v not in (None, "")}
        parts = [f"<select{flatatt(final_attrs)}>"]
        for option_value, label in self.choices:
            v = "" if option_value is None else str(option_value)
            parts.append('<option value="%s"%s>%s</option>' % (
                escape(v), " selected" if v in selected else "", escape(str(label))))
        parts.append("</select>")
        return mark_safe("".join(parts))


# What an employee may change about themselves from My Details. Everything
# else (name, date of birth, IDs, job fields) stays with HR. Bank details
# are here because people change banks; like every field on this form they
# only take effect once an approver accepts them.
SELF_EDIT_FIELDS = (
    "personal_email", "personal_mobile", "present_address", "permanent_address",
    "blood_group", "date_of_marriage",
    "emergency_contact_name1", "emergency_contact_relation1", "emergency_contact_mobile1",
    "emergency_contact_name2", "emergency_contact_relation2", "emergency_contact_mobile2",
    "name_as_per_bank", "salary_account_number", "ifsc_code",
    "photo",
)


class EmployeeSelfEditForm(forms.ModelForm):
    """An employee editing their own personal details. Saving it never
    changes the record: the view turns it into an EmployeeChangeRequest
    that an approver accepts or rejects."""

    class Meta:
        model = Employee
        fields = SELF_EDIT_FIELDS
        widgets = {
            "photo": forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
            "date_of_marriage": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "present_address": forms.Textarea(attrs={"rows": 2}),
            "permanent_address": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            css = "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            field.widget.attrs.setdefault("class", css)

    def clean_photo(self):
        return EmployeeForm.clean_photo(self)

    def clean_salary_account_number(self):
        value = (self.cleaned_data.get("salary_account_number") or "").replace(" ", "")
        if value and not (value.isdigit() and 9 <= len(value) <= 18):
            raise forms.ValidationError("Enter the account number as 9 to 18 digits, no letters or symbols.")
        return value

    def clean_ifsc_code(self):
        import re
        value = (self.cleaned_data.get("ifsc_code") or "").strip().upper()
        if value and not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", value):
            raise forms.ValidationError("Enter a valid IFSC code, e.g. SBIN0001234 (11 characters, 5th is zero).")
        return value

    PHOTO_MAX_BYTES = 2 * 1024 * 1024
    PHOTO_FORMATS = {"JPEG", "PNG", "WEBP"}


class _WeekOffDaysField(forms.MultipleChoiceField):
    """Day checkboxes that also accept the stored "5,6" form, and treat a
    blank entry as "nothing ticked" instead of an invalid choice."""

    def to_python(self, value):
        if isinstance(value, str):
            value = value.split(",")
        return [str(v).strip() for v in (value or []) if str(v).strip()]


class EmployeeForm(forms.ModelForm):
    class Meta:
        model = Employee
        fields = [
            'company', 'branch', 'salutation', 'first_name', 'middle_name', 'last_name',
            'father_name', 'gender', 'blood_group', 'date_of_birth', 'place_of_birth',
            'personal_email', 'present_address', 'permanent_address', 'personal_mobile',
            'date_of_marriage', 'employee_code', 'designation', 'department',
            'use_department_defaults', 'reporting_person', 'manager',
            'date_of_joining', 'date_of_confirmation', 'location', 'shift_start_time', 'shift_end_time',
            'week_off_days', 'is_night_shift', 'biometric_device_user_id',
            'pan_no', 'aadhar_no', 'voter_id', 'passport', 'uan_no', 'pf_no', 'esic_no',
            'name_as_per_bank', 'salary_account_number', 'ifsc_code',
            'emergency_contact_name1', 'emergency_contact_relation1', 'emergency_contact_mobile1',
            'emergency_contact_name2', 'emergency_contact_relation2', 'emergency_contact_mobile2',
            'status', 'photo', 'is_fresher',
        ]


        widgets = {
            "photo": forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
            "date_of_birth": forms.DateInput(attrs={"type": "date"}),
            "date_of_joining": forms.DateInput(attrs={"type": "date"}),
            "date_of_confirmation": forms.DateInput(attrs={"type": "date"}),
            "date_of_marriage": forms.DateInput(attrs={"type": "date"}),  # ✅ date picker
            'shift_start_time': forms.TimeInput(attrs={'type': 'time'}),
            'shift_end_time': forms.TimeInput(attrs={'type': 'time'}),
        }
        
    PHOTO_MAX_BYTES = 2 * 1024 * 1024
    PHOTO_FORMATS = {"JPEG", "PNG", "WEBP"}

    # Stored on the model as "5,6"; picked here as one checkbox per day, so
    # someone can be off Saturday + Sunday, or Friday + Saturday.
    week_off_days = _WeekOffDaysField(
        choices=[(str(n), name) for n, name in Employee.WEEKDAY_CHOICES],
        required=False,
        label="Weekly Off Days",
        widget=forms.CheckboxSelectMultiple,
    )

    def clean_week_off_days(self):
        days = sorted({int(d) for d in self.cleaned_data.get("week_off_days") or []})
        if len(days) == 7:
            raise forms.ValidationError("At least one day of the week must be a working day.")
        return ",".join(str(d) for d in days)

    def clean_photo(self):
        # ImageField already rejects files Pillow can't open as an image;
        # this narrows it to common web formats and caps the size.
        photo = self.cleaned_data.get("photo")
        if photo and hasattr(photo, "image"):  # a newly uploaded file
            if photo.size > self.PHOTO_MAX_BYTES:
                raise forms.ValidationError("Photo must be 2 MB or smaller.")
            if (photo.image.format or "").upper() not in self.PHOTO_FORMATS:
                raise forms.ValidationError("Photo must be a JPG, PNG or WEBP image.")
        return photo

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'
        # Archived branches/companies shouldn't be offered for a new
        # assignment, but an employee already pointing at one (since
        # archived) must keep it selectable so saving the form doesn't
        # silently blank the field out.
        self.fields['branch'].queryset = Branch.objects.filter(
            Q(is_active=True) | Q(pk=self.instance.branch_id)
        )
        self.fields['company'].queryset = Company.objects.filter(
            Q(status='active') | Q(pk=self.instance.company_id)
        )

        # ── Department & reporting line ────────────────────────────────
        # Department is stored as a name (a CharField predating the
        # Department model), so this is a dropdown of defined department
        # names rather than a ModelChoiceField. Any legacy free-text value
        # already on the record stays selectable so editing an employee
        # can't silently blank out their department.
        dept_names = list(
            Department.objects.filter(is_active=True).values_list('name', flat=True)
        )
        current_dept = (self.instance.department or '').strip()
        if current_dept and current_dept.lower() not in {n.lower() for n in dept_names}:
            dept_names.append(current_dept)
        self.fields['department'] = forms.ChoiceField(
            choices=[('', '--- Select Department ---')] + [(n, n) for n in sorted(dept_names)],
            required=False, label='Department',
        )
        self.fields['department'].widget.attrs['class'] = 'form-control'

        # Approvers must be real, currently-employed people, and nobody can
        # approve their own requests.
        approver_qs = Employee.objects.filter(status='Active').order_by('first_name', 'last_name')
        if self.instance.pk:
            approver_qs = approver_qs.exclude(pk=self.instance.pk)
        for field_name in ('reporting_person', 'manager'):
            field = self.fields[field_name]
            field.queryset = approver_qs.only('id', 'first_name', 'last_name')
            field.required = False
            field.widget = FastSelect(attrs={'class': 'form-control'})
            field.widget.choices = field.choices

        # Rendered as a real checkbox, not a text input.
        self.fields['use_department_defaults'].widget = forms.CheckboxInput(
            attrs={'class': 'form-check-input'}
        )

        # The checkboxes need a list of the stored days, not the "5,6" text.
        self.fields['week_off_days'].widget.attrs['class'] = 'form-check-input'
        # Also when bound: "changed" is worked out against this initial value.
        stored = self.initial.get('week_off_days', self.instance.week_off_days)
        if isinstance(stored, str):
            self.initial['week_off_days'] = [d.strip() for d in stored.split(',') if d.strip()]

    def clean(self):
        cleaned = super().clean()
        # A disabled input submits nothing, so when the employee follows
        # their department the posted reporting person/manager is ignored
        # outright and taken from the department instead -- the form must
        # not be the thing that decides this, since the disabled state is
        # only a client-side convenience.
        if cleaned.get('use_department_defaults'):
            department = Department.objects.filter(
                name__iexact=(cleaned.get('department') or '').strip(), is_active=True
            ).first()
            if department is not None:
                cleaned['reporting_person'] = department.reporting_person
                cleaned['manager'] = department.manager
        return cleaned



# Create an inline formset for PreviousEmployment related to Employee.
PreviousEmploymentFormSet = inlineformset_factory(
    Employee,
    PreviousEmployment,
    fields=['employer_name', 'from_date', 'to_date', 'last_ctc'],
    extra=1,
    can_delete=True,
    widgets={
        'from_date': forms.DateInput(attrs={'type': 'date'}),
        'to_date': forms.DateInput(attrs={'type': 'date'}),
    }
)

class EmployeeAttachmentForm(forms.ModelForm):
    file = forms.FileField(required=False)

    class Meta:
        model = EmployeeAttachment
        fields = ['id', 'file_name', 'other_file_name', 'file']
        widgets = {
            'file_name': forms.Select(attrs={
                'class': 'form-control attachment-type',
            }),
            'other_file_name': forms.TextInput(attrs={
                'class': 'form-control',
                'style': 'min-width:260px;',
                'placeholder': 'Enter document name'
            })
        }


EmployeeAttachmentFormSet = inlineformset_factory(
    Employee,
    EmployeeAttachment,
    form=EmployeeAttachmentForm,
    extra=1,
    can_delete=True
)



AttachmentFormSet = inlineformset_factory(
    Employee,
    EmployeeAttachment,
    form=EmployeeAttachmentForm,
    extra=1,
    can_delete=True
)

# AttachmentFormSet = inlineformset_factory(
#     Employee, EmployeeAttachment,
#     fields=['file'], extra=1, can_delete=True
# )


# class PreviousEmploymentAttachmentForm(forms.ModelForm):
#     class Meta:
#         model = PreviousEmploymentAttachment
#         fields = ['file', 'document_name']


# PreviousEmploymentAttachmentFormSet = inlineformset_factory(
#     PreviousEmployment,
#     PreviousEmploymentAttachment,
#     form=PreviousEmploymentAttachmentForm,
#     extra=1,
#     can_delete=True
# )


# class EmployeeEditForm(forms.ModelForm):
#     class Meta:
#         model = Employee
#         fields = "__all__"

#     def __init__(self, *args, **kwargs):
#         super().__init__(*args, **kwargs)
#         for field in self.fields.values():
#             field.widget.attrs['class'] = 'form-control'

    # assets = forms.ModelMultipleChoiceField(queryset=Asset.objects.all(), widget=forms.CheckboxSelectMultiple, required=False)
    # def save(self, commit=True):
    #     employee = super().save(commit=False)
    #     for asset in self.cleaned_data['assets']:
    #         asset.asset_status = "Returned"
    #         asset.save()
    #     if commit:
    #         employee.save()
    #     return employee


class BranchForm(forms.ModelForm):
    class Meta:
        model= Branch
        fields = [
            'branch_name',
            'branch_address',
        ]
        widgets = {
            'branch_name': forms.TextInput(attrs={'class':'form-control'}),
            'branch_address': forms.Textarea(attrs={'class':'form-control', "rows": 4}),
        }

        
class OffboardingForm(forms.ModelForm):
    class Meta:
        model = Offboarding
        fields = [
            'employee', 'date_of_resignation', 'date_of_relieving',
            'experience_certificate', 'relieving_letter', 'other_documents', 'fnf_documents'
        ]
        widgets = {
            'employee': forms.Select(attrs={'class': 'form-control'}),
            'date_of_resignation': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'date_of_relieving': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'experience_certificate': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'relieving_letter': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'other_documents': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'fnf_documents': forms.ClearableFileInput(attrs={'class': 'form-control'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        resignation = cleaned_data.get('date_of_resignation')
        relieving = cleaned_data.get('date_of_relieving')
        if resignation and relieving and relieving < resignation:
            self.add_error('date_of_relieving', 'Date of relieving cannot be before date of resignation.')
        return cleaned_data

class AssetHandoverForm(forms.ModelForm):
    class Meta:
        model = AssetHandover
        fields = [
            'asset_type', 'quantity', 'condition_on_return',
            'remarks', 'asset_photo', 'receipt', 'returned'
        ]
        widgets = {
            'asset_type': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Laptop'}),
            'quantity': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'condition_on_return': forms.Select(attrs={'class': 'form-control'}),
            'remarks': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'asset_photo': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'receipt': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'returned': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

AssetHandoverFormSet = inlineformset_factory(
    Offboarding,
    AssetHandover,
    form=AssetHandoverForm,
    extra=1,
    can_delete=True
)


LOGO_MAX_BYTES = 2 * 1024 * 1024
LOGO_FORMATS = {"JPEG", "PNG"}  # what the PDF salary slip can draw


def validate_company_logo(upload):
    """Reject anything that isn't a PNG/JPG image of 2 MB or less."""
    from PIL import Image
    if upload.size > LOGO_MAX_BYTES:
        raise forms.ValidationError("Logo must be 2 MB or smaller.")
    try:
        upload.seek(0)
        fmt = (Image.open(upload).format or "").upper()
    except Exception:
        raise forms.ValidationError("Logo must be a JPG or PNG image.")
    finally:
        upload.seek(0)
    if fmt not in LOGO_FORMATS:
        raise forms.ValidationError("Logo must be a JPG or PNG image.")


class CompanyForm(forms.ModelForm):
    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        if logo and hasattr(logo, "content_type"):  # a newly uploaded file
            validate_company_logo(logo)
        return logo

    class Meta:
        model = Company
        fields = "__all__"
        widgets = {
            "logo": forms.ClearableFileInput(attrs={"class": "form-control", "accept": "image/png,image/jpeg"}),
            "short_name": forms.TextInput(attrs={"class": "form-control"}),
            "name": forms.TextInput(attrs={"class": "form-control"}),
         "phone": forms.TextInput(attrs={"class": "form-control"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            
            "address": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
            "tan_number": forms.TextInput(attrs={"class": "form-control"}),
            "pan_number": forms.TextInput(attrs={"class": "form-control"}),
            "employer_pf": forms.TextInput(attrs={"class": "form-control"}),
            "ptrc_number": forms.TextInput(attrs={"class": "form-control"}),
            "ptec_number": forms.TextInput(attrs={"class": "form-control"}),
            "esic_number": forms.TextInput(attrs={"class": "form-control"}),
            "status": forms.Select(attrs={"class": "form-select"}),
        }




class SalaryMasterForm(forms.ModelForm):
    class Meta:
        model = SalaryMaster
        fields = [
            # Dropdowns
            'pf_deducted', 
            'gratuity_applicable', 
            'esic_applicable',

            # Salary Components (Monthly and Annually)
            'gross_ctc_pm', 
            'gross_ctc_pa', 
            'basic_pm', 
            'basic_pa', 
            'hra_pm', 
            'hra_pa', 
            'sp_allowance_pm', 
            'sp_allowance_pa', 
            'allowance1_pm', 
            'allowance1_pa', 
            'allowance2_pm', 
            'allowance2_pa',

            # Guaranteed Cash
            'guaranteed_cash_pm', 
            'guaranteed_cash_pa',

            # Cost to Company
            'ctc_pm', 
            'ctc_pa',

            # Deductions
            'pf_er_cont_pm', 
            'pf_er_cont_pa', 
            'esic_er_cont_pm', 
            'esic_er_cont_pa', 
            'pf_ee_cont_pm', 
            'pf_ee_cont_pa', 
            'esic_ee_cont_pm', 
            'esic_ee_cont_pa',

            # Profession Tax
            'profession_tax_pm', 
            'profession_tax_pa',

            # Net Salary
            'net_salary_pm', 
            'net_salary_pa',
        ]

        # Adding widgets for better customization
        widgets = {
            'pf_deducted': forms.Select(choices=[(True, "Yes"), (False, "No")]),
            'gratuity_applicable': forms.Select(choices=[(True, "Yes"), (False, "No")]),
            'esic_applicable': forms.Select(choices=[(True, "Yes"), (False, "No")]),
            'gross_ctc_pm': forms.NumberInput(attrs={'step': '0.01'}),
            'gross_ctc_pa': forms.NumberInput(attrs={'step': '0.01'}),
            # Add similar widgets for other fields as required...
        }



class AttendanceForm(forms.ModelForm):
    class Meta:
        model = Attendance
        fields = ["employee", "date", "in_time", "out_time","status","count","late"]





class PayrollSettingsForm(forms.ModelForm):
    class Meta:
        model = PayrollSettings
        exclude = ['company']
        widgets = {
            'is_auto': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'from_date': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'From Date (e.g. 27)'}),
            'to_date': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'To Date (e.g. 26)'}),
            'max_leave_balance': forms.NumberInput(attrs={'class': 'form-control'}),
            'earned_leaves_per_year': forms.NumberInput(attrs={'class': 'form-control'}),
            'grace_period_minutes': forms.NumberInput(attrs={'class': 'form-control'}),
            'pf_percentage': forms.NumberInput(attrs={'class': 'form-control'}),
            'esic_percentage': forms.NumberInput(attrs={'class': 'form-control'}),
            'gratuity_percentage': forms.NumberInput(attrs={'class': 'form-control'}),
            'professional_tax': forms.NumberInput(attrs={'class': 'form-control'}),
            'bonus_percentage': forms.NumberInput(attrs={'class': 'form-control'}),
            'basic_percentage': forms.NumberInput(attrs={'class': 'form-control'}),
            'hra_percentage': forms.NumberInput(attrs={'class': 'form-control'}),
            'basic_cap': forms.NumberInput(attrs={'class': 'form-control'}),
        }


class LeaveSettingsForm(forms.ModelForm):
    class Meta:
        model = LeaveSettings
        fields = '__all__'
        widgets = {
            'carry_forward': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'reset_month': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Month (1-12)'}),
        }




class LeaveCreditPolicyForm(forms.ModelForm):
    class Meta:
        model = LeaveCreditPolicy
        fields = [
            "credit_1_limit", "credit_2_limit",
            "credit_low", "credit_mid", "credit_high"
        ]
        widgets = {
            "credit_1_limit": forms.NumberInput(attrs={"class": "form-control"}),
            "credit_2_limit": forms.NumberInput(attrs={"class": "form-control"}),
            "credit_low": forms.NumberInput(attrs={"class": "form-control"}),
            "credit_mid": forms.NumberInput(attrs={"class": "form-control"}),
            "credit_high": forms.NumberInput(attrs={"class": "form-control"}),
        }



class LeaveApplicationForm(forms.ModelForm):
    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start_date"), cleaned.get("end_date")
        employee = cleaned.get("employee") or getattr(self.instance, "employee", None)
        is_half_day = cleaned.get("is_half_day")
        if start and end and end < start:
            self.add_error("end_date", "End date must be on or after the start date.")
        if is_half_day and start and end and start != end:
            self.add_error("end_date", "Half-day leave must be for one date only.")
        if is_half_day and not cleaned.get("half_day_period"):
            self.add_error("half_day_period", "Select first half or second half.")
        if not is_half_day:
            cleaned["half_day_period"] = ""
        handover = cleaned.get("work_handover_to")
        if employee and handover and employee.pk == handover.pk:
            self.add_error("work_handover_to", "Work handover must be assigned to another employee.")
        if handover and handover.status != "Active":
            self.add_error("work_handover_to", "Select an active employee.")
        if employee and handover:
            employee_team = (employee.department or "").strip().casefold()
            handover_team = (handover.department or "").strip().casefold()
            if not employee_team or employee_team != handover_team:
                self.add_error("work_handover_to", "Work handover must be assigned to an employee from the same team.")
        # Employee self-service applications require a handover. Existing
        # admin/on-behalf workflows remain compatible with older records.
        if "employee" not in self.fields and self.fields["work_handover_to"].required and not handover:
            self.add_error("work_handover_to", "Work handover is required.")
        return cleaned

    class Meta:
        model = LeaveApplication
        fields = ['employee', 'start_date', 'end_date', 'is_half_day', 'half_day_period', 'work_handover_to', 'reason']
        widgets = {
            'employee': forms.Select(attrs={'class':'form-control'}),
            'start_date': forms.DateInput(attrs={'type':'date','class':'form-control'}),
            'end_date': forms.DateInput(attrs={'type':'date','class':'form-control'}),
            'is_half_day': forms.CheckboxInput(attrs={'class':'form-check-input'}),
            'half_day_period': forms.Select(attrs={'class':'form-select'}),
            'work_handover_to': forms.Select(attrs={'class':'form-select'}),
            'reason': forms.Textarea(attrs={'class':'form-control','rows':3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        handover_qs = Employee.objects.filter(status='Active').order_by('first_name', 'last_name')
        selected_employee = self.instance.employee if self.instance and self.instance.employee_id else None
        if not selected_employee and self.data.get('employee'):
            selected_employee = Employee.objects.filter(pk=self.data.get('employee')).first()
        if selected_employee and selected_employee.department:
            handover_qs = handover_qs.filter(department__iexact=selected_employee.department.strip())
        self.fields['work_handover_to'].queryset = handover_qs
        self.fields['work_handover_to'].label = 'Work handover to'
        self.fields['work_handover_to'].empty_label = 'Select an employee'
        self.fields['is_half_day'].label = 'Half-day leave'
        self.fields['half_day_period'].label = 'Half-day period'
        self.fields['half_day_period'].required = False





class AdvanceCreateForm(forms.ModelForm):
    advance_amount = forms.IntegerField(min_value=1)
    default_months = forms.IntegerField(min_value=1, max_value=60)

    class Meta:
        model = AdvanceMaster
        fields = ['employee', 'advance_amount', 'default_months', 'start_date']
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}),
        }


class AdvanceEditForm(forms.ModelForm):
    """Edit an existing advance's amount/months/start date -- the employee
    isn't editable here (that's a different advance, not a correction to
    this one). See advance_edit in views.py for how a change is actually
    applied to the schedule once already-paid EMIs exist."""
    advance_amount = forms.IntegerField(min_value=1)
    default_months = forms.IntegerField(min_value=1, max_value=60)

    class Meta:
        model = AdvanceMaster
        fields = ['advance_amount', 'default_months', 'start_date']
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}),
        }

class PaymentForm(forms.Form):
    amount = forms.IntegerField(min_value=1, label="Amount (₹)")
    note = forms.CharField(widget=forms.Textarea(attrs={'rows':2}), required=False)

class SkipMonthForm(forms.Form):
    # expects due_month in YYYY-MM-DD (first of month)
    due_month = forms.DateField(widget=forms.HiddenInput())











# forms.py - Holiday Calendar Forms

from django import forms
from django.forms import inlineformset_factory
from .models import (
    Holiday,
    HolidayCalendar,
    HolidayType,
    MonthlyEarnedLeaves,
    HalfDayScenario,
    PayrollSettings,
)
from datetime import date


class HolidayForm(forms.ModelForm):
    """Form for creating/editing holidays"""
    
    class Meta:
        model = Holiday
        fields = ['holiday_date', 'name', 'holiday_type', 'status', 'description', 'is_national', 'applies_to_all_employees']
        widgets = {
            'holiday_date': forms.DateInput(attrs={
                'type': 'date',
                'class': 'form-control',
                'min': date.today().isoformat(),
            }),
            'name': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g., Republic Day',
            }),
            'holiday_type': forms.Select(attrs={
                'class': 'form-control',
            }),
            'status': forms.Select(attrs={
                'class': 'form-control',
            }),
            'description': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Add any additional details...',
            }),
            'is_national': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
            'applies_to_all_employees': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Archived holiday types shouldn't be offered for a new holiday, but
        # one already using an archived type must stay selectable so saving
        # the form doesn't silently blank the field out.
        self.fields['holiday_type'].queryset = HolidayType.objects.filter(
            Q(is_active=True) | Q(pk=self.instance.holiday_type_id)
        )

    def clean_holiday_date(self):
        holiday_date = self.cleaned_data.get('holiday_date')

        if holiday_date and holiday_date < date.today():
            raise forms.ValidationError(
                'Holiday date cannot be in the past.'
            )

        # Check if an active holiday already exists for this date -- an
        # archived one on the same date is fine to co-exist with (matches
        # the unique_active_holiday_date DB constraint).
        existing = Holiday.objects.filter(
            holiday_date=holiday_date, is_active=True
        ).exclude(id=self.instance.id)

        if existing.exists():
            raise forms.ValidationError(
                f'A holiday already exists for {holiday_date.strftime("%B %d, %Y")}.'
            )
        
        return holiday_date
    
    def clean_name(self):
        name = self.cleaned_data.get('name', '').strip()
        
        if not name:
            raise forms.ValidationError('Holiday name is required.')
        
        if len(name) < 3:
            raise forms.ValidationError('Holiday name must be at least 3 characters long.')
        
        if len(name) > 200:
            raise forms.ValidationError('Holiday name must not exceed 200 characters.')
        
        return name


class HolidayCalendarForm(forms.ModelForm):
    """Form for creating/editing holiday calendars"""
    
    class Meta:
        model = HolidayCalendar
        fields = ['branch', 'year', 'name', 'description', 'is_active']
        widgets = {
            'branch': forms.Select(attrs={
                'class': 'form-control',
            }),
            'year': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': date.today().year,
                'max': date.today().year + 10,
            }),
            'name': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g., Mumbai Holiday Calendar 2025',
            }),
            'description': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
            }),
            'is_active': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }
    
    def clean_year(self):
        year = self.cleaned_data.get('year')
        
        if year < date.today().year:
            raise forms.ValidationError('Year cannot be in the past.')
        
        if year > date.today().year + 10:
            raise forms.ValidationError('Year must be within the next 10 years.')
        
        return year


class MonthlyEarnedLeavesForm(forms.ModelForm):
    """Form for editing monthly earned leaves"""
    
    class Meta:
        model = MonthlyEarnedLeaves
        fields = ['earned_leaves', 'is_auto_generated']
        widgets = {
            # ✅ FIXED: Use NumberInput instead of DecimalInput
            'earned_leaves': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.5',
                'min': '0',
                'max': '31',
                'type': 'number',  # Explicitly set type
            }),
            'is_auto_generated': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }
    
    def clean_earned_leaves(self):
        earned_leaves = self.cleaned_data.get('earned_leaves')
        
        if earned_leaves < 0:
            raise forms.ValidationError('Earned leaves cannot be negative.')
        
        if earned_leaves > 31:
            raise forms.ValidationError('Earned leaves cannot exceed 31 days per month.')
        
        return earned_leaves



class HalfDayScenarioForm(forms.ModelForm):
    """Form for creating/editing half-day scenarios"""
    
    class Meta:
        model = HalfDayScenario
        fields = ['scenario_date', 'scenario_type', 'description', 'credit_count', 'is_approved']
        widgets = {
            'scenario_date': forms.DateInput(attrs={
                'type': 'date',
                'class': 'form-control',
            }),
            'scenario_type': forms.Select(attrs={
                'class': 'form-control',
            }),
            'description': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'e.g., Heavy rain closure',
            }),
            # ✅ FIXED: Use NumberInput instead of DecimalInput
            'credit_count': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.5',
                'min': '0.5',
                'max': '1.0',
                'type': 'number',
            }),
            'is_approved': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }
    
    def clean_scenario_date(self):
        scenario_date = self.cleaned_data.get('scenario_date')
        
        if scenario_date and scenario_date < date.today():
            raise forms.ValidationError(
                'Scenario date cannot be in the past.'
            )
        
        return scenario_date
    
    def clean_description(self):
        description = self.cleaned_data.get('description', '').strip()
        
        if not description:
            raise forms.ValidationError('Description is required.')
        
        if len(description) > 500:
            raise forms.ValidationError('Description must not exceed 500 characters.')
        
        return description
    
    def clean_credit_count(self):
        credit_count = self.cleaned_data.get('credit_count')
        
        if credit_count not in [0.5, 1.0]:
            raise forms.ValidationError('Credit count must be either 0.5 or 1.0 days.')
        
        return credit_count


class BulkHolidayImportForm(forms.Form):
    """Form for bulk importing holidays from CSV/Excel"""
    
    csv_file = forms.FileField(
        label='CSV/Excel File',
        help_text='File should contain columns: holiday_date, name, holiday_type, status',
        widget=forms.FileInput(attrs={
            'class': 'form-control',
            'accept': '.csv,.xlsx,.xls',
        })
    )
    
    year = forms.IntegerField(
        label='Year',
        initial=date.today().year,
        widget=forms.NumberInput(attrs={
            'class': 'form-control',
            'min': date.today().year,
        })
    )
    
    is_national = forms.BooleanField(
        label='Apply to All Branches (National)',
        required=False,
        widget=forms.CheckboxInput(attrs={
            'class': 'form-check-input',
        })
    )
    
    def clean_csv_file(self):
        csv_file = self.cleaned_data.get('csv_file')
        
        if csv_file:
            # Check file size (max 5MB)
            if csv_file.size > 5 * 1024 * 1024:
                raise forms.ValidationError('File size must not exceed 5MB.')
            
            # Check file extension
            allowed_extensions = ['.csv', '.xlsx', '.xls']
            file_name = csv_file.name
            if not any(file_name.endswith(ext) for ext in allowed_extensions):
                raise forms.ValidationError('File must be CSV or Excel format.')
        
        return csv_file


class PayrollSettingsForm(forms.ModelForm):
    """Form for configuring payroll settings"""
    
    class Meta:
        model = PayrollSettings
        fields = [
            'is_auto',
            'from_date',
            'to_date',
            'grace_period_minutes',
            'max_leave_balance',
            'earned_leaves_per_year',
            'financial_year_start_month',
            'carry_forward',
            'reset_month',
            'pf_percentage',
            'esic_percentage',
            'gratuity_percentage',
            'professional_tax',
            'basic_percentage',
            'hra_percentage',
            'basic_cap',
        ]
        widgets = {
            'is_auto': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
            'from_date': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '1',
                'max': '31',
                'placeholder': 'Day of month',
            }),
            'to_date': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '1',
                'max': '31',
                'placeholder': 'Day of month',
            }),
            'grace_period_minutes': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '0',
                'placeholder': 'Minutes',
            }),
            'max_leave_balance': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '0',
            }),
            'earned_leaves_per_year': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '0',
                'max': '365',
            }),
            'financial_year_start_month': forms.Select(
                choices=[(i, ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][i-1]) for i in range(1, 13)],
                attrs={
                    'class': 'form-control',
                }
            ),
            'carry_forward': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
            'reset_month': forms.Select(
                choices=[(None, 'None')] + [(i, ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][i-1]) for i in range(1, 13)],
                attrs={
                    'class': 'form-control',
                }
            ),
            # ✅ FIXED: Use NumberInput with step for decimal values
            'pf_percentage': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.01',
                'min': '0',
                'max': '100',
                'type': 'number',
            }),
            'esic_percentage': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.01',
                'min': '0',
                'max': '100',
                'type': 'number',
            }),
            'gratuity_percentage': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.01',
                'min': '0',
                'max': '100',
                'type': 'number',
            }),
            'professional_tax': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.01',
                'min': '0',
                'type': 'number',
            }),
            'basic_percentage': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.01',
                'min': '0',
                'max': '100',
                'type': 'number',
            }),
            'hra_percentage': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.01',
                'min': '0',
                'max': '100',
                'type': 'number',
            }),
            'basic_cap': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.01',
                'min': '0',
                'type': 'number',
            }),
        }
    
    def clean(self):
        cleaned_data = super().clean()
        
        is_auto = cleaned_data.get('is_auto')
        from_date = cleaned_data.get('from_date')
        to_date = cleaned_data.get('to_date')
        
        if not is_auto:
            if not from_date or not to_date:
                raise forms.ValidationError(
                    'From Date and To Date are required for manual payroll periods.'
                )
            
            if from_date >= to_date:
                raise forms.ValidationError(
                    'To Date must be after From Date.'
                )
        
        return cleaned_data
