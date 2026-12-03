from django.db import migrations


FEATURE = {
    "key": "request_history_all",
    "name": "View All Employee Requests",
    "category": "Requests & Approvals",
    "has_view": True,
    "has_create": False,
    "has_edit": False,
    "has_approve": False,
    "sort_order": 10,
}


def seed_feature(apps, schema_editor):
    Feature = apps.get_model("website", "Feature")
    Group = apps.get_model("auth", "Group")
    RoleFeaturePermission = apps.get_model("website", "RoleFeaturePermission")

    feature, _ = Feature.objects.update_or_create(
        key=FEATURE["key"], defaults=FEATURE
    )
    for role_name in ("Super Admin", "Admin", "HR"):
        role = Group.objects.filter(name=role_name).first()
        if role:
            RoleFeaturePermission.objects.update_or_create(
                role=role,
                feature=feature,
                defaults={"can_view": True},
            )


def remove_feature(apps, schema_editor):
    apps.get_model("website", "Feature").objects.filter(
        key=FEATURE["key"]
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("website", "0070_attendance_download_permission")]

    operations = [migrations.RunPython(seed_feature, remove_feature)]
