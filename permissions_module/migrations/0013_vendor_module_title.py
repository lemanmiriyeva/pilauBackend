from django.db import migrations


def rename(apps, schema_editor):
    Module = apps.get_model("permissions_module", "Module")
    Module.objects.filter(key="partnyor-sirketler").update(
        title="Vendor şirkətlər",
        description="Vendor şirkətlərin qeydiyyatı və təşkilatlarla əlaqələndirilməsi.",
    )


def revert(apps, schema_editor):
    Module = apps.get_model("permissions_module", "Module")
    Module.objects.filter(key="partnyor-sirketler").update(
        title="Partnyor şirkətlər",
        description="Partnyor şirkətlərin qeydiyyatı və təşkilatlarla əlaqələndirilməsi.",
    )


class Migration(migrations.Migration):
    dependencies = [("permissions_module", "0012_remove_top_level_tesdiq_axini")]
    operations = [migrations.RunPython(rename, revert)]
