from django.db import migrations, models


def _seed_attendance_download(apps, schema_editor):
    Feature = apps.get_model("website", "Feature")
    RoleFeaturePermission = apps.get_model("website", "RoleFeaturePermission")
    Group = apps.get_model("auth", "Group")
    feature = Feature.objects.filter(key="attendance_register").first()
    if not feature:
        return
    feature.has_download = True
    feature.save(update_fields=["has_download"])
    for role_name in ("Super Admin", "Admin", "Payroll Officer"):
        role = Group.objects.filter(name=role_name).first()
        if role:
            RoleFeaturePermission.objects.filter(role=role, feature=feature).update(can_download=True)


class Migration(migrations.Migration):
    dependencies = [("website", "0069_leaveapplication_half_day_period_and_more")]

    operations = [
        migrations.AddField(
            model_name="feature",
            name="has_download",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="rolefeaturepermission",
            name="can_download",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(_seed_attendance_download, migrations.RunPython.noop),
    ]
