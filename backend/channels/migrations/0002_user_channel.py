"""Keep existing ledger identities and their permissions on the private model."""

from django.db import migrations


def move_permissions(apps, schema_editor, source, target, label):
    alias = schema_editor.connection.alias
    types = apps.get_model("contenttypes", "ContentType").objects.using(alias)
    permissions = apps.get_model("auth", "Permission").objects.using(alias)
    content = types.filter(app_label="channels", model=source).first()
    if content is None:
        return
    content.model = target
    content.save(using=alias, update_fields=["model"])
    for action in ("add", "change", "delete", "view"):
        permissions.filter(content_type=content, codename=f"{action}_{source}").update(
            codename=f"{action}_{target}", name=f"Can {action} {label}"
        )


def forwards(apps, schema_editor):
    move_permissions(apps, schema_editor, "channel", "userchannel", "用户渠道")


def backwards(apps, schema_editor):
    # On rollback discard only the removed public catalog's permissions.
    types = apps.get_model("contenttypes", "ContentType").objects.using(
        schema_editor.connection.alias
    )
    types.filter(app_label="channels", model="channel").delete()
    move_permissions(apps, schema_editor, "userchannel", "channel", "渠道")


class Migration(migrations.Migration):
    dependencies = [
        ("portfolio", "0013_move_channel_to_channels"),
        ("channels", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("admin", "0003_logentry_add_action_flag_choices"),
    ]

    operations = [
        # The explicit db_table doesn't change until AlterModelTable. Manage content
        # types here too, so migrate and MigrationExecutor perform the same rename.
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.RenameModel("Channel", "UserChannel")],
        ),
        migrations.AlterModelTable("userchannel", None),
        migrations.RunPython(forwards, backwards),
    ]
