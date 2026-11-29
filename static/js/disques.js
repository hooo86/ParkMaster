/* Formulaire équipement (administration) : n'affiche que les lignes de disque utilisées, plus un bouton
   « Ajouter un disque » qui fait apparaître la ligne suivante. */
(function () {
  "use strict";
  document.addEventListener("DOMContentLoaded", function () {
    var lignes = [];
    for (var i = 1; i <= 12; i++) {
      var champ = document.getElementById("id_disque_" + i + "_taille");
      if (!champ) break;
      lignes.push({ ligne: champ.closest(".form-row"), taille: champ, type: document.getElementById("id_disque_" + i + "_type") });
    }
    if (!lignes.length) return;
    var derniere = 0;
    lignes.forEach(function (l, k) { if (l.taille.value || (l.type && l.type.value)) derniere = k; });
    lignes.forEach(function (l, k) { if (l.ligne && k > derniere) l.ligne.hidden = true; });
    var bouton = document.createElement("button");
    bouton.type = "button";
    bouton.className = "button bouton-ajout-disque";
    bouton.textContent = "+ Ajouter un disque";
    bouton.addEventListener("click", function () {
      var suivante = lignes.find(function (l) { return l.ligne && l.ligne.hidden; });
      if (suivante) { suivante.ligne.hidden = false; suivante.taille.focus(); }
      if (!lignes.some(function (l) { return l.ligne && l.ligne.hidden; })) bouton.hidden = true;
    });
    var derniereLigne = lignes[lignes.length - 1].ligne;
    if (derniereLigne) derniereLigne.parentNode.insertBefore(bouton, derniereLigne.nextSibling);
    if (!lignes.some(function (l) { return l.ligne && l.ligne.hidden; })) bouton.hidden = true;
  });
})();
