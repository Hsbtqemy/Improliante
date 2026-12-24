---
passe: Identité visuelle — Bricolage et grain papier
chantier: VIT-3
duree: 15 min
derniere: —
---

# QA — les titres en Bricolage sur le grain papier

Le fond et la police ont été choisis le 24 décembre 2026 (voir `pilotage/VIT-3.md`).
Cette passe vérifie qu'ils tiennent partout ; elle ne rouvre pas le choix. Le
contraste AA des dix-huit palettes est mesuré par les tests.

## Reste

### Sur `/`, une page artiste et une page spectacle
- [ ] Le grain ne salit ni les portraits ni les affiches
- [ ] Le logo « L'Improliante », qui suit la police de titre, se lit comme un logo
- [ ] Les accents et ligatures sont justes sur « créations », « Améliorations », « Théo Nguyen »
- [ ] Cache vidé puis page rechargée : aucun saut visible des titres au chargement

### Aux extrêmes
- [ ] Le couple tient sur la palette 2 (sombre chaud) et la 17 (vert néon/jaune acide)
- [ ] À 375 px, « Nuit blanche à Villeurbanne » ne dépasse pas trois lignes et ne casse pas de mot
- [ ] Un spectacle sans affiche garde une page équilibrée, portée par son titre
- [ ] « Couleurs du site » s'ouvre, change la palette, et le choix survit à un changement de page
