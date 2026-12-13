// Tema claro/escuro do painel.
//
// O Pico CSS já tem os dois temas: basta o atributo data-theme="light" ou "dark" no <html>.
// Este script escolhe o tema e liga a chave (o "switch") do cabeçalho.
//
// Ele é carregado no <head> SEM "defer", de propósito: assim o tema é aplicado antes de a
// página aparecer. Com "defer", a página piscaria clara por um instante antes de escurecer.
(function () {
  "use strict";

  var STORAGE_KEY = "triagem-tema";
  var root = document.documentElement;

  function savedTheme() {
    try {
      var value = localStorage.getItem(STORAGE_KEY);
      return value === "light" || value === "dark" ? value : null;
    } catch (error) {
      // Navegador com armazenamento bloqueado (ex.: modo privado restrito): segue sem salvar.
      return null;
    }
  }

  function systemTheme() {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }

  function applyTheme(theme) {
    root.setAttribute("data-theme", theme);
  }

  // 1. Na primeira visita, segue o sistema operacional; depois, a escolha salva.
  applyTheme(savedTheme() || systemTheme());

  // 2. Quando a página termina de carregar, liga a chave do cabeçalho.
  document.addEventListener("DOMContentLoaded", function () {
    var toggle = document.getElementById("theme-toggle");
    if (!toggle) {
      return;
    }
    toggle.checked = root.getAttribute("data-theme") === "dark";
    // Só depois de a chave já estar na posição certa a animação é ligada (veja painel.css).
    // Dois quadros de espera: o navegador desenha a chave parada antes de a animação valer.
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        root.setAttribute("data-theme-ready", "");
      });
    });
    toggle.addEventListener("change", function () {
      var theme = toggle.checked ? "dark" : "light";
      applyTheme(theme);
      try {
        localStorage.setItem(STORAGE_KEY, theme);
      } catch (error) {
        // Sem armazenamento, o tema vale só até fechar a página.
      }
    });
  });
})();
