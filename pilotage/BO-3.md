---
chantier: BO-3
statut: interrompu
---

# BO-3 — un site à la taille de l'association

**Arrêté sur** — menus allégés, publication directe, deux espaces de documents et
modèles de factures livrés d'un bloc, commit `3105fdb`, 24 décembre 2026.

## Reste

### Livré
- [x] Rail à deux groupes : quatre entrées membre, cinq entrées bureau
- [x] Budget, assemblées et reçus fiscaux hors des menus, réactivables dans Réglages > Fonctions, données intactes
- [x] Un membre publie et retire lui-même spectacles, dates et page ; le bureau retire avec un motif
- [x] Documents : Association, Troupe, et envoi au bureau avec suivi
- [x] Devis, factures et avoirs dans une liste, modèles à compléter, annulation en un geste

### Vérifications
- [ ] Relecture sur la pull request, puis passe `qa/site-simplifie.md`
- [ ] Une personne du bureau qui n'a jamais vu l'outil fait une facture depuis un modèle sans aide

### Arbitrages
- [ ] Prévenir le bureau par e-mail quand un document arrive : aujourd'hui il ne le voit qu'en ouvrant « À faire »
- [ ] Une fonction en veille reste atteignable par son adresse : suffisant, ou faut-il fermer les écrans

## Contexte

**Le constat du 24 décembre 2026** : trop de fonctions pour une toute petite
structure, des outils difficiles à prendre en main, une navigation complexe. À
garder : la page publique et collective, et l'espace personnel.

**En veille plutôt que supprimé.** Le budget, les assemblées et les reçus sont écrits
et testés ; les effacer coûterait plus que de les taire. Le compte-rendu d'AG
s'écrit à part et se dépose dans Association.

**La publication directe renverse une décision antérieure** (« le bureau publie »).
Le drapeau `modifie_apres_publication`, qui servait aux retouches, porte
maintenant aussi la première mise en ligne.

**La numérotation des factures n'a pas bougé** : c'est une obligation légale. Seuls
les mots et le nombre d'étapes ont changé.
