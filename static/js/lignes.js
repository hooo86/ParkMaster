/* Double-clic sur une ligne de liste : ouvre la fiche correspondante.
   - listes de l'administration (#result_list) : le lien de la ligne (première colonne cliquable) ;
   - listes ParcMaster (table.tableau) : l'attribut data-href de la ligne, sinon son premier lien.
   Les clics dans un champ, une case, un bouton ou un lien gardent leur comportement normal. */
(function () {
  "use strict";
  var IGNORER = "input, select, textarea, button, label, a, summary";

  function cible(tr) {
    if (tr.dataset.href) return tr.dataset.href;
    var lien = tr.querySelector("th a[href]") || tr.querySelector("a[href]:not([href='#'])");
    return lien ? lien.getAttribute("href") : null;
  }

  function lignes() {
    return document.querySelectorAll("#result_list tbody tr, table.tableau tbody tr");
  }

  document.addEventListener("dblclick", function (ev) {
    var tr = ev.target.closest("#result_list tbody tr, table.tableau tbody tr");
    if (!tr || ev.target.closest(IGNORER)) return;
    var url = cible(tr);
    if (!url) return;
    if (window.getSelection) window.getSelection().removeAllRanges();
    if (ev.ctrlKey || ev.metaKey) window.open(url, "_blank");
    else window.location.href = url;
  });

  document.addEventListener("DOMContentLoaded", function () {
    lignes().forEach(function (tr) {
      if (cible(tr)) {
        tr.classList.add("ligne-ouvrable");
        if (!tr.title) tr.title = "Double-cliquez pour ouvrir";
      }
    });
  });
})();
