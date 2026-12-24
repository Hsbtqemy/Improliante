"""Les compteurs de la limite d'envois quittent le cache pour leur propre table.

La table `cache_partage` ne servait qu'à eux et ne contient que des décomptes
d'une heure au plus : elle est supprimée, rien n'est à reprendre.
"""

from django.core.management import call_command
from django.db import migrations, models


def supprimer_cache(apps, schema_editor):
    schema_editor.execute("DROP TABLE IF EXISTS cache_partage")


def recreer_cache(apps, schema_editor):
    call_command(
        "createcachetable",
        "cache_partage",
        database=schema_editor.connection.alias,
        verbosity=0,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("common", "0001_cache_partage"),
    ]

    operations = [
        migrations.CreateModel(
            name="CompteurDebit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("empreinte", models.CharField(max_length=64, unique=True)),
                ("nombre", models.PositiveIntegerField(default=0)),
                (
                    "expire_le",
                    models.DateTimeField(
                        db_index=True, verbose_name="fin de la fenêtre"
                    ),
                ),
            ],
            options={
                "verbose_name": "compteur de débit",
                "verbose_name_plural": "compteurs de débit",
            },
        ),
        migrations.RunPython(supprimer_cache, recreer_cache),
    ]
