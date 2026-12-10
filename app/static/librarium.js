"use strict";

const favoritesKey = "librarium.favorite-editions";
const favoritePage = document.querySelector("[data-favorites-page]");
const maximumId = 2147483647;
let fallbackIds = [];
let toastTimer;
let favoriteRequest;

function savedIds() {
  try {
    const ids = JSON.parse(localStorage.getItem(favoritesKey) || "[]");
    if (Array.isArray(ids)) {
      fallbackIds = [...new Set(ids.filter(id => Number.isInteger(id) && id > 0 && id <= maximumId))];
    }
  } catch {
    // The local list is still available for the current page if storage is blocked.
  }
  return fallbackIds;
}

function announce(message) {
  const toast = document.querySelector(".toast");
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 2500);
}

function saveIds(ids) {
  fallbackIds = ids;
  try {
    localStorage.setItem(favoritesKey, JSON.stringify(ids));
    return true;
  } catch {
    return false;
  }
}

function updateFavorites(ids = savedIds()) {
  const saved = new Set(ids);
  document.querySelectorAll("[data-favorite-count]").forEach(node => {
    node.textContent = String(saved.size);
    node.closest("a").setAttribute("aria-label", "Избранное, сохранено: " + saved.size);
  });
  document.querySelectorAll("[data-favorite]").forEach(button => {
    const added = saved.has(Number(button.dataset.favorite));
    const label = added ? "Убрать из избранного" : "В избранное";
    button.setAttribute("aria-pressed", String(added));
    button.setAttribute("aria-label", button.dataset.bookTitle ? label + " — " + button.dataset.bookTitle : label);
    const text = button.querySelector("[data-favorite-label]");
    if (text) text.textContent = label;
  });
}

function trackImage(img) {
  const cover = img.closest(".cover");
  if (!cover) return;
  const show = () => cover.classList.add("has-image");
  const hide = () => {
    cover.classList.remove("has-image");
    img.remove();
  };
  img.addEventListener("load", show, {once: true});
  img.addEventListener("error", hide, {once: true});
  if (img.complete && img.naturalWidth) show();
}

function coverUrl(value) {
  if (!value || /[\s\\]/u.test(value)) return null;
  try {
    const url = new URL(value);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
    if (["books.google.com", "archive.org", "www.gutenberg.org", "gutenberg.org"].includes(url.hostname)
        || url.hostname.endsWith(".googleusercontent.com")) {
      url.protocol = "https:";
    }
    return url.href;
  } catch {
    return null;
  }
}

const priceNumber = new Intl.NumberFormat("ru-RU", {minimumFractionDigits: 0, maximumFractionDigits: 2});
function localPrice(book) {
  const amount = (price, currency) => priceNumber.format(Number(price)) + " " + currency;
  if (book.min_price !== null && book.price_currency) {
    return amount(book.min_price, book.price_currency);
  }
  const prices = Object.entries(book.prices_by_currency || {});
  return prices.length ? prices.map(([currency, value]) => amount(value, currency)).join(" · ") : "Цена не указана";
}

function favoriteCard(book) {
  const card = document.querySelector("#favorite-card").content.firstElementChild.cloneNode(true);
  const title = card.querySelector("[data-card-title]");
  const coverLink = card.querySelector("[data-card-cover-link]");
  const cover = card.querySelector(".cover");
  const author = book.authors.join(", ");
  title.textContent = book.title;
  title.title = book.title;
  title.href = coverLink.href = "/books/" + String(book.id);
  coverLink.setAttribute("aria-label", book.title);
  cover.classList.add("tone-" + (book.id % 5));
  card.querySelector("[data-card-cover-title]").textContent = book.title;
  card.querySelector("[data-card-cover-author]").textContent = book.authors[0] || "";
  card.querySelector("[data-card-author]").textContent = author || "Автор не указан";
  const names = book.source_names || [];
  const source = names.length > 1 ? names.length + " источника" : (names[0] || "");
  card.querySelector("[data-card-source]").textContent = [source, book.published_year].filter(Boolean).join(" · ");
  card.querySelector("[data-card-price]").textContent = localPrice(book);
  const button = card.querySelector("[data-favorite]");
  button.dataset.favorite = String(book.id);
  button.dataset.bookTitle = book.title;
  const url = coverUrl(book.image_url);
  if (url) {
    const img = document.createElement("img");
    img.alt = "Обложка «" + book.title + "»";
    img.loading = "lazy";
    img.decoding = "async";
    img.referrerPolicy = "no-referrer";
    cover.append(img);
    trackImage(img);
    img.src = url;
  }
  return card;
}

async function renderFavorites(ids = savedIds()) {
  if (!favoritePage) return;
  if (favoriteRequest) favoriteRequest.abort();
  const controller = new AbortController();
  favoriteRequest = controller;
  const grid = favoritePage.querySelector("[data-favorites-grid]");
  const empty = favoritePage.querySelector("[data-favorites-empty]");
  const loading = favoritePage.querySelector("[data-favorites-loading]");
  const error = favoritePage.querySelector("[data-favorites-error]");
  const clear = favoritePage.querySelector("[data-clear-favorites]");
  grid.replaceChildren();
  clear.hidden = !ids.length;
  empty.hidden = Boolean(ids.length);
  loading.hidden = !ids.length;
  error.hidden = true;
  if (!ids.length) return;

  let missing = 0;
  let failures = 0;
  for (let offset = 0; offset < ids.length && !controller.signal.aborted; offset += 10) {
    const books = await Promise.all(ids.slice(offset, offset + 10).map(async id => {
      try {
        const response = await fetch("/api/books/" + id, {signal: controller.signal});
        if (response.status === 404) {
          missing += 1;
          return null;
        }
        if (!response.ok) throw new Error("Catalogue unavailable");
        return await response.json();
      } catch {
        failures += 1;
        return null;
      }
    }));
    if (controller.signal.aborted) return;
    books.filter(Boolean).forEach(book => grid.append(favoriteCard(book)));
  }
  loading.hidden = true;
  if (missing || failures) {
    error.textContent = [
      missing ? "Недоступных изданий в сохранённом списке: " + missing + "." : "",
      failures ? "Не удалось получить часть данных. Попробуйте обновить страницу." : "",
    ].filter(Boolean).join(" ");
    error.hidden = false;
  }
  updateFavorites(ids);
}

function changeFavorites(ids, message) {
  const persisted = saveIds(ids);
  updateFavorites(ids);
  renderFavorites(ids);
  announce(persisted ? message : "Не удалось сохранить список в браузере.");
}

function initNavigation() {
  const menu = document.querySelector(".menu-toggle");
  const nav = document.querySelector(".main-nav");
  const toggle = open => {
    menu.setAttribute("aria-expanded", String(open));
    nav.classList.toggle("is-open", open);
  };
  menu.addEventListener("click", () => toggle(menu.getAttribute("aria-expanded") !== "true"));
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && menu.getAttribute("aria-expanded") === "true") {
      toggle(false);
      menu.focus();
    }
  });
  nav.addEventListener("click", () => toggle(false));
}

function initCatalog() {
  const form = document.querySelector("[data-catalog-form]");
  const forms = document.querySelectorAll("form[action='/catalog']");
  forms.forEach(search => search.addEventListener("submit", event => {
    event.preventDefault();
    const params = new URLSearchParams();
    for (const [key, value] of new FormData(search)) {
      const field = String(value).trim();
      if (field && !(key === "sort" && field === "title") && !(key === "order" && field === "asc")) {
        params.set(key, field);
      }
    }
    search.setAttribute("aria-busy", "true");
    const query = params.toString();
    window.location.assign("/catalog" + (query ? "?" + query : ""));
  }));
  window.addEventListener("pageshow", () => forms.forEach(search => search.removeAttribute("aria-busy")));
  if (!form) return;
  const filters = form.querySelector("[data-filter-panel]");
  const mobile = window.matchMedia("(max-width: 700px)");
  filters.open = !mobile.matches;
  mobile.addEventListener("change", event => { filters.open = !event.matches; });
  form.querySelectorAll("[data-auto-sort]").forEach(select => {
    select.addEventListener("change", () => form.requestSubmit());
  });
}

document.querySelectorAll("[data-cover]").forEach(trackImage);
initNavigation();
initCatalog();
updateFavorites();
renderFavorites();
document.addEventListener("click", event => {
  const button = event.target.closest("[data-favorite]");
  if (!button) return;
  const id = Number(button.dataset.favorite);
  if (!Number.isInteger(id) || id < 1 || id > maximumId) return;
  const ids = savedIds();
  const exists = ids.includes(id);
  changeFavorites(exists ? ids.filter(item => item !== id) : [id, ...ids],
    exists ? "Издание убрано из избранного." : "Издание добавлено в избранное.");
});
window.addEventListener("storage", event => {
  if (event.key === favoritesKey || event.key === null) {
    updateFavorites();
    renderFavorites();
  }
});
window.addEventListener("pageshow", event => {
  if (event.persisted) {
    updateFavorites();
    renderFavorites();
  }
});
if (favoritePage) {
  const dialog = favoritePage.querySelector("[data-favorites-dialog]");
  favoritePage.querySelector("[data-clear-favorites]").addEventListener("click", () => {
    dialog.returnValue = "";
    dialog.showModal();
  });
  dialog.addEventListener("close", () => {
    if (dialog.returnValue === "clear") changeFavorites([], "Избранное очищено.");
  });
}

