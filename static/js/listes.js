/* Listes déroulantes filtrables (tous les formulaires).
   Toute liste à choix unique de plus de 8 éléments devient un champ de saisie :
   - la liste ouverte n'affiche que 8 lignes à la fois (défilement au-delà) ;
   - dès la première lettre tapée, seuls les éléments dont un mot commence par la saisie restent affichés
     (sans tenir compte des accents ni des majuscules) ;
   - flèches haut/bas, Entrée pour choisir, Échap pour annuler.
   Le <select> d'origine reste dans la page (masqué) : il porte la valeur envoyée avec le formulaire et reçoit
   l'événement « change », donc les comportements existants (envoi automatique, boutons +/✎ de l'admin) continuent.
   Exclusions : listes multiples, actions de l'admin, sélecteurs doubles, data-natif. */
(function () {
  "use strict";
  var MIN_OPTIONS = 9, LIGNES = 8, MAX_AFFICHE = 400;

  function normaliser(t) {
    return (t || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();
  }

  function correspond(libelle, saisie) {
    if (!saisie) return true;
    var l = normaliser(libelle);
    if (l.indexOf(saisie) === 0) return true;
    // un mot du libellé commence par la saisie (« dr » trouve « Direction Régionale – DR Est »)
    return l.split(/[\s\-–—/(),.:'’_]+/).some(function (mot) { return mot.indexOf(saisie) === 0; });
  }

  function eligible(sel) {
    if (sel.multiple || sel.dataset.natif !== undefined || sel.dataset.lfPret) return false;
    if (sel.name === "action" || sel.closest(".selector, .empty-form, .actions, [data-natif]")) return false;
    return sel.options.length >= MIN_OPTIONS;
  }

  function ameliorer(sel) {
    if (!eligible(sel)) return;
    sel.dataset.lfPret = "1";
    var largeur = sel.offsetWidth;
    var bloc = document.createElement("div");
    bloc.className = "lf";
    if (largeur > 0) bloc.style.width = largeur + "px";
    var champ = document.createElement("input");
    champ.type = "text";
    champ.className = "lf-saisie";
    champ.setAttribute("autocomplete", "off");
    champ.setAttribute("role", "combobox");
    champ.setAttribute("aria-expanded", "false");
    champ.setAttribute("aria-label", sel.getAttribute("aria-label") || (sel.labels && sel.labels[0] ? sel.labels[0].textContent.trim() : sel.name));
    if (sel.id) { champ.id = sel.id + "_lf"; if (sel.labels) Array.prototype.forEach.call(sel.labels, function (l) { l.htmlFor = champ.id; }); }
    var liste = document.createElement("ul");
    liste.className = "lf-liste";
    liste.setAttribute("role", "listbox");
    liste.hidden = true;
    bloc.appendChild(champ);
    bloc.appendChild(liste);
    sel.parentNode.insertBefore(bloc, sel);
    sel.classList.add("lf-masque");
    sel.tabIndex = -1;
    // la validation « obligatoire » passe sur le champ visible (un <select> masqué bloquerait l'envoi en silence)
    if (sel.required) { sel.dataset.lfRequis = "1"; sel.required = false; }

    var actif = -1, elements = [];

    function libelleCourant() {
      var o = sel.options[sel.selectedIndex];
      return o && o.value !== "" ? o.text.trim() : "";
    }
    function placeholder() {
      var vide = Array.prototype.find.call(sel.options, function (o) { return o.value === ""; });
      return vide ? vide.text.replace(/^-+$/, "").trim() || "Choisir…" : "Choisir…";
    }
    function synchroniser() {
      champ.value = libelleCourant();
      champ.placeholder = placeholder();
      champ.disabled = sel.disabled;
      champ.required = !!sel.dataset.lfRequis;
      bloc.hidden = sel.hidden;   // suit l'affichage de la liste d'origine (attribut hidden posé par un script)
    }

    function hauteur() {
      var premier = liste.querySelector("li");
      var h = premier ? premier.offsetHeight || 34 : 34;
      liste.style.maxHeight = (h * LIGNES + 2) + "px";
    }

    function remplir(saisie) {
      var q = normaliser(saisie);
      liste.innerHTML = "";
      elements = [];
      var n = 0;
      Array.prototype.forEach.call(sel.options, function (o, i) {
        if (o.disabled && o.value === "") return;
        if (!correspond(o.text, q)) return;
        n += 1;
        if (n > MAX_AFFICHE) return;
        var li = document.createElement("li");
        li.setAttribute("role", "option");
        li.textContent = o.text.trim() || "—";
        li.dataset.index = i;
        if (i === sel.selectedIndex) li.classList.add("choisi");
        if (o.value === "") li.classList.add("vide");
        li.addEventListener("mousedown", function (ev) { ev.preventDefault(); choisir(i); });
        liste.appendChild(li);
        elements.push(li);
      });
      if (!elements.length) {
        var rien = document.createElement("li");
        rien.className = "lf-rien";
        rien.textContent = "Aucun résultat";
        liste.appendChild(rien);
      } else if (n > MAX_AFFICHE) {
        var plus = document.createElement("li");
        plus.className = "lf-rien";
        plus.textContent = (n - MAX_AFFICHE) + " autres… affinez la saisie";
        liste.appendChild(plus);
      }
      actif = q ? 0 : elements.findIndex(function (li) { return li.classList.contains("choisi"); });
      marquer();
    }

    function marquer() {
      elements.forEach(function (li, k) { li.classList.toggle("actif", k === actif); });
      if (actif >= 0 && elements[actif]) elements[actif].scrollIntoView({ block: "nearest" });
    }

    function ouvrir(saisie) {
      if (sel.disabled) return;
      remplir(saisie || "");
      liste.hidden = false;
      champ.setAttribute("aria-expanded", "true");
      hauteur();
      placer();
      window.addEventListener("scroll", replacer, true);
      window.addEventListener("resize", replacer);
      marquer();
    }

    // Position calculée par rapport à l'écran (position: fixed) : la liste passe au-dessus des blocs qui masquent
    // leur débordement (lignes des formulaires de l'admin, cartes, tableaux défilants).
    function placer() {
      var r = champ.getBoundingClientRect();
      var h = liste.offsetHeight;
      var enHaut = window.innerHeight - r.bottom < h + 8 && r.top > h + 8;   // pas la place en bas : vers le haut
      liste.style.left = r.left + "px";
      liste.style.minWidth = r.width + "px";
      liste.style.top = enHaut ? (r.top - h - 4) + "px" : (r.bottom + 4) + "px";
    }
    function replacer(ev) {
      if (liste.hidden) return;
      if (ev && ev.target === liste) return;   // défilement à l'intérieur de la liste
      var r = champ.getBoundingClientRect();
      if (r.bottom < 0 || r.top > window.innerHeight) { fermer(true); champ.blur(); return; }
      placer();
    }

    function fermer(restaurer) {
      window.removeEventListener("scroll", replacer, true);
      window.removeEventListener("resize", replacer);
      liste.hidden = true;
      champ.setAttribute("aria-expanded", "false");
      if (restaurer) synchroniser();
    }

    function choisir(i) {
      var change = sel.selectedIndex !== i;
      sel.selectedIndex = i;
      synchroniser();
      fermer(false);
      if (change) {
        sel.dispatchEvent(new Event("input", { bubbles: true }));
        sel.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }

    champ.addEventListener("focus", function () { champ.select(); ouvrir(""); });
    champ.addEventListener("click", function () { if (liste.hidden) ouvrir(""); });
    champ.addEventListener("input", function () { ouvrir(champ.value); });
    champ.addEventListener("blur", function () { fermer(true); });
    champ.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        if (liste.hidden) { ouvrir(""); return; }
        actif = Math.max(0, Math.min(elements.length - 1, actif + (ev.key === "ArrowDown" ? 1 : -1)));
        marquer();
      } else if (ev.key === "Enter") {
        if (!liste.hidden && actif >= 0 && elements[actif]) { ev.preventDefault(); choisir(+elements[actif].dataset.index); }
      } else if (ev.key === "Escape") {
        if (!liste.hidden) { ev.preventDefault(); fermer(true); }
      } else if (ev.key === "Tab") {
        if (!liste.hidden && champ.value && actif >= 0 && elements[actif] && normaliser(champ.value) !== normaliser(libelleCourant())) {
          choisir(+elements[actif].dataset.index);
        }
      }
    });

    // la liste d'origine peut changer (option ajoutée par la fenêtre « + » de l'admin, liste rechargée par un script)
    new MutationObserver(function () { synchroniser(); if (!liste.hidden) remplir(champ.value); })
      .observe(sel, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled", "hidden"] });
    sel.addEventListener("change", synchroniser);
    synchroniser();
  }

  function tout(racine) {
    (racine || document).querySelectorAll("select").forEach(ameliorer);
  }

  document.addEventListener("DOMContentLoaded", function () { tout(document); });
  // lignes ajoutées dans les formulaires « en ligne » de l'admin
  document.addEventListener("formset:added", function (ev) { tout(ev.target); });
  window.ListesFiltrables = { ameliorer: ameliorer, tout: tout };
})();
