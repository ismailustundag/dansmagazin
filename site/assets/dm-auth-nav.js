(() => {
  const AUTH_KEY = "dm_auth";
  const labels = {
    tr: { account: "Giriş / Kayıt Ol", profile: "Profil", cart: "Sepet", logout: "Çıkış" },
    en: { account: "Sign in / Register", profile: "Profile", cart: "Cart", logout: "Sign out" },
    es: { account: "Entrar / Registrarse", profile: "Perfil", cart: "Carrito", logout: "Cerrar sesión" },
  };

  const language = () => {
    const value = localStorage.getItem("dm_lang") || document.documentElement.lang || "tr";
    return labels[value] ? value : "tr";
  };

  const session = () => {
    try {
      const value = JSON.parse(localStorage.getItem(AUTH_KEY) || "null");
      if (value?.expiresAt && Date.parse(value.expiresAt) <= Date.now()) {
        localStorage.removeItem(AUTH_KEY);
        return null;
      }
      return value?.token ? value : null;
    } catch (_) {
      localStorage.removeItem(AUTH_KEY);
      return null;
    }
  };

  const refresh = () => {
    const authenticated = Boolean(session());
    const text = labels[language()];
    document.querySelectorAll(".dm-nav [data-auth-extra]").forEach(link => link.remove());
    document.querySelectorAll(".dm-nav a[href*='/hesabim/'], .dm-nav a[data-auth-nav]").forEach(link => {
      if (link.dataset.authExtra) return;
      link.dataset.authNav = "";
      link.dataset.authAction = authenticated ? "logout" : "account";
      link.textContent = authenticated ? text.logout : text.account;
      link.href = authenticated ? "#" : "/hesabim/?mode=register";
      if (authenticated) {
        const profile = document.createElement("a");
        profile.href = "/hesabim/";
        profile.dataset.authExtra = "profile";
        profile.textContent = text.profile;
        const cart = document.createElement("a");
        cart.href = "/sepet/";
        cart.dataset.authExtra = "cart";
        cart.textContent = text.cart;
        link.before(profile, cart);
      }
      if (link.dataset.authBound === "1") return;
      link.dataset.authBound = "1";
      link.addEventListener("click", event => {
        if (link.dataset.authAction !== "logout") return;
        event.preventDefault();
        localStorage.removeItem(AUTH_KEY);
        window.dispatchEvent(new CustomEvent("dm:auth-changed"));
        location.assign("/");
      });
    });
  };

  window.DMAuthNav = { refresh };
  document.addEventListener("DOMContentLoaded", refresh);
  window.addEventListener("storage", event => {
    if (event.key === AUTH_KEY || event.key === "dm_lang") refresh();
  });
  window.addEventListener("dm:auth-changed", refresh);
})();
