// Bascule mobile (menu burger) des navigations : en-tête public ET sidebar de
// l'espace connecté. Chaque bouton `[data-bascule-nav]` pilote l'élément désigné
// par son `aria-controls`.
//
// Amélioration progressive : sans JS, le bouton reste masqué (attribut `hidden`
// posé dans le gabarit) et la navigation s'affiche normalement — donc utilisable
// sans script. Avec JS, sur petit écran, la navigation est repliée par défaut et
// pilotée par le bouton (aria-expanded). Sur grand écran, elle est toujours
// visible et le bouton reste masqué.
(function () {
  "use strict";

  // Le rail tient à partir de 48rem ; les huit liens publics, sur une rangée, à
  // partir de 64rem seulement (mêmes seuils que site.css).
  var SEUILS = { "nav-espace": "47.999rem", "site-nav": "63.999rem" };

  function activer(bouton) {
    var cible = document.getElementById(bouton.getAttribute("aria-controls"));
    if (!cible) {
      return;
    }
    var petitEcran = window.matchMedia("(max-width: " + SEUILS[cible.id] + ")");

    function synchroniser() {
      if (petitEcran.matches) {
        // Mobile : bouton actif, navigation repliée par défaut.
        bouton.hidden = false;
        bouton.setAttribute("aria-expanded", "false");
        cible.hidden = true;
      } else {
        // Desktop : navigation toujours visible, bouton masqué.
        bouton.hidden = true;
        bouton.setAttribute("aria-expanded", "true");
        cible.hidden = false;
      }
    }

    bouton.addEventListener("click", function () {
      var ouvert = bouton.getAttribute("aria-expanded") === "true";
      bouton.setAttribute("aria-expanded", String(!ouvert));
      cible.hidden = ouvert;
    });

    // matchMedia : addEventListener('change') moderne, addListener en repli.
    if (petitEcran.addEventListener) {
      petitEcran.addEventListener("change", synchroniser);
    } else if (petitEcran.addListener) {
      petitEcran.addListener(synchroniser);
    }

    synchroniser();
  }

  document.querySelectorAll("[data-bascule-nav]").forEach(activer);

  // Le rail tient en neuf entrées : « Mon espace » et « Gestion » restent ouverts.
  // Seul « Le site » (liens publics, visible en mobile) se replie, pour ne pas
  // doubler la hauteur du tiroir. Sans JS, il s'ouvre au toucher comme tout <details>.
})();
