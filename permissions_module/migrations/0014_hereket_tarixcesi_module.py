from django.db import migrations


def add_module(apps, schema_editor):
    Module = apps.get_model("permissions_module", "Module")
    panel = Module.objects.filter(key="inzibatci-paneli", parent=None).first()
    if panel:
        Module.objects.get_or_create(
            key="hereket-tarixcesi", parent=panel,
            defaults={
                "title": "Hərəkət tarixçəsi",
                "description": "İstifadəçilərin sistemdə etdiyi bütün əməliyyatların jurnalı (kim, nə vaxt, nəyi).",
                "icon": "history", "order": 9,
            },
        )


def remove_module(apps, schema_editor):
    apps.get_model("permissions_module", "Module").objects.filter(key="hereket-tarixcesi").delete()


class Migration(migrations.Migration):
    dependencies = [("permissions_module", "0013_vendor_module_title")]
    operations = [migrations.RunPython(add_module, remove_module)]
