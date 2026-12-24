"""Lecture prudente des paramètres d'une requête."""

from __future__ import annotations


def cle_entiere(valeur: str | None) -> int | None:
    """L'identifiant porté par un paramètre d'URL ou de formulaire, ou `None`.

    `isdigit()` ne suffit pas : il dit oui à « ² », que `int()` refuse — et la
    page tombait en erreur 500. `None` ne désigne aucune ligne en base."""
    return int(valeur) if valeur and valeur.isdecimal() else None
