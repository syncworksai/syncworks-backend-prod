from django.db import migrations


def align_empty_legacy_invoice(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    invoice = apps.get_model("user_accounts", "Invoice")
    table = invoice._meta.db_table
    q = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"LOCK TABLE {q(table)} IN ACCESS EXCLUSIVE MODE")
        columns = {c.name for c in schema_editor.connection.introspection.get_table_description(cursor, table)}
        missing = [f for f in invoice._meta.local_fields if f.column not in columns]
        if not missing:
            return
        cursor.execute(f"SELECT EXISTS(SELECT 1 FROM {q(table)})")
        if cursor.fetchone()[0]:
            raise RuntimeError("Legacy invoice rows require explicit reconciliation; no changes made.")
    # Only empty legacy installations reach this path. Preserve the table,
    # primary keys, foreign keys and all existing columns.
    for field in missing:
        schema_editor.add_field(invoice, field)
    expected = {f.column for f in invoice._meta.local_fields}
    for column in sorted(columns - expected):
        # Legacy required columns are not supplied by the current ORM.
        # Retain them, but allow current-model inserts on the empty install.
        schema_editor.execute(f"ALTER TABLE {q(table)} ALTER COLUMN {q(column)} DROP NOT NULL")


class Migration(migrations.Migration):
    dependencies = [("user_accounts", "0142_service_request_submission")]
    operations = [migrations.RunPython(align_empty_legacy_invoice)]
