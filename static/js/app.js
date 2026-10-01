/* Small progressive enhancements: mobile menu, dropdown closing, suggestion lists, chart tooltips. */
(function () {
  "use strict";

  // Mobile sidebar
  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-nav-toggle]")) {
      document.body.classList.toggle("nav-open");
    } else if (event.target.closest(".scrim")) {
      document.body.classList.remove("nav-open");
    }
    // Text boxes with suggestions: open the list on click, like a select
    var suggest = event.target.closest("input[list]");
    if (suggest && suggest.showPicker) {
      try { suggest.showPicker(); } catch (e) { /* not supported: typing still shows the list */ }
    }
    // Close open dropdowns when clicking elsewhere
    document.querySelectorAll("details.dropdown[open]").forEach(function (d) {
      if (!d.contains(event.target)) d.removeAttribute("open");
    });
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      document.body.classList.remove("nav-open");
      document.querySelectorAll("details.dropdown[open]").forEach(function (d) { d.removeAttribute("open"); });
    }
  });

  // Chart tooltips: any element with data-tip (HTML allowed, generated server-side and escaped there)
  var tip = null;
  function place(event) {
    var x = event.clientX + 14, y = event.clientY + 14;
    var rect = tip.getBoundingClientRect();
    if (x + rect.width > window.innerWidth - 8) x = event.clientX - rect.width - 14;
    if (y + rect.height > window.innerHeight - 8) y = event.clientY - rect.height - 14;
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }
  document.addEventListener("mouseover", function (event) {
    var el = event.target.closest("[data-tip]");
    if (!el) return;
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "tooltip";
      tip.setAttribute("role", "tooltip");
      document.body.appendChild(tip);
    }
    tip.innerHTML = el.getAttribute("data-tip");
    tip.hidden = false;
    place(event);
  });
  document.addEventListener("mousemove", function (event) {
    if (tip && !tip.hidden && event.target.closest("[data-tip]")) place(event);
  });
  document.addEventListener("mouseout", function (event) {
    if (tip && event.target.closest("[data-tip]") && !event.relatedTarget?.closest?.("[data-tip]")) tip.hidden = true;
  });
})();
