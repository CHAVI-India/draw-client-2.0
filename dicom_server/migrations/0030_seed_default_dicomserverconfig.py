"""Seed the DicomServerConfig singleton with default values.

The DICOM service (and the web UI) expect exactly one configuration row at
pk=1. Without it, a fresh install has no AE title / host / port for the
standalone SCP process to bind, so the service would fail to start.

This is a create-if-missing seed: existing deployments keep their
configured values untouched.
"""

from django.db import migrations


def seed_default_config(apps, schema_editor):
    DicomServerConfig = apps.get_model('dicom_server', 'DicomServerConfig')
    DicomServerConfig.objects.get_or_create(pk=1)


class Migration(migrations.Migration):

    dependencies = [
        ('dicom_server', '0029_remove_dicomserverconfig_auto_start_and_more'),
    ]

    operations = [
        migrations.RunPython(seed_default_config, migrations.RunPython.noop),
    ]
