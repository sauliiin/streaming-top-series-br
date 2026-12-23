const dialog = document.querySelector("#movie-detail");
const reviewDialog = document.querySelector("#review-detail");
const select = (selector) => dialog.querySelector(selector);
const ratingFmt = new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const decimal = (value) => ratingFmt.format(value);
const percent = (value) => `${Math.round(value)}%`;
const ratingSources = [
  ["imdb", "IMDb", decimal],
  ["tomatoes", "Tomatometer", percent],
  ["popcorn", "RT Público", percent],
  ["metacritic", "Metacritic", Math.round],
  ["letterboxd", "Letterboxd", (v) => `${decimal(v / 2)}/5`],
  ["trakt", "Trakt", percent],
  ["tmdb", "TMDB", decimal],
  ["metacriticuser", "Metacritic Users", decimal],
  ["rogerebert", "Roger Ebert", (v) => `${decimal(v)}/4`],
  ["myanimelist", "MyAnimeList", decimal],
];

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value != null) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function text(selector, value) {
  const node = select(selector);
  node.textContent = value;
  node.hidden = !value;
}

function tmdbImage(path, size) {
  return /^\/[\w.-]+\.(?:jpe?g|png|webp)$/i.test(path ?? "") ? `https://image.tmdb.org/t/p/${size}${path}` : "";
}

function setArtwork(item, details) {
  const backdrop = select(".movie-detail-backdrop");
  const url = tmdbImage(details.backdrop_path, "w1280") || item.poster;
  backdrop.hidden = !url;
  backdrop.onerror = () => { backdrop.hidden = true; };
  if (url) backdrop.src = url;
  else backdrop.removeAttribute("src");

  const title = select("#movie-detail-title");
  title.textContent = item.title;
  const source = tmdbImage(details.logo_path, "w500");
  if (source) {
    const logo = new Image();
    logo.alt = item.title;
    logo.src = source;
    logo.addEventListener("error", () => logo.replaceWith(item.title), { once: true });
    title.replaceChildren(logo);
  }
}

function setMetadata(item, details) {
  const minutes = details.runtime;
  const hours = Math.floor(minutes / 60);
  const duration = [hours && `${hours}h`, minutes % 60 && `${minutes % 60}min`].filter(Boolean).join(" ");
  const date = details.release_date?.split("-").reverse().join("/") || item.year;
  const seasons = details.seasons && `${details.seasons} temporada${details.seasons > 1 ? "s" : ""}`;
  const meta = [date, details.certification, duration, seasons, details.genres?.slice(0, 3).join(" · ")].filter(Boolean);
  select(".movie-detail-meta").replaceChildren(...meta.map((part) => element("span", part)));
  select(".movie-detail-meta").hidden = !meta.length;
  text(".movie-detail-overview", details.overview || "");
  text(".movie-detail-credits", [
    details.directors?.length && `Direção: ${details.directors.join(", ")}`,
    details.studios?.length && `Estúdio: ${details.studios.join(", ")}`,
  ].filter(Boolean).join("  ·  "));
}

function setRatings(item, details) {
  // MDBList supplies Letterboxd on a ten-point scale and TMDB as a percentage.
  const values = { ...details.ratings };
  if (details.tmdb_score) values.tmdb = details.tmdb_score;
  else if (values.tmdb != null) values.tmdb /= 10;
  if (item.score != null) values[item.score_source] = item.score;
  const ratings = select(".movie-detail-ratings");
  ratings.replaceChildren();
  for (const [source, name, format] of ratingSources) {
    const value = values[source];
    if (!Number.isFinite(value)) continue;
    const badge = element("li");
    badge.dataset.source = source;
    if (source === "tomatoes" || source === "popcorn") badge.dataset.fresh = String(value >= 60);
    badge.append(element("strong", format(value)), element("span", name));
    ratings.append(badge);
  }
  ratings.scrollLeft = 0;
}

// The daily job resolves the video ID, so the click always opens a single
// destination without an asynchronous popup or an intermediate gallery.
function trailerUrl(item, details) {
  if (/^vi\d+$/.test(details.imdb_trailer)) return `https://www.imdb.com/video/${details.imdb_trailer}/`;
  if (/^[\w-]{11}$/.test(details.youtube_trailer ?? "")) {
    return `https://www.youtube.com/watch?v=${details.youtube_trailer}`;
  }
  const year = details.release_date?.slice(0, 4) || item.year;
  const query = [item.title, year, "trailer oficial"].filter(Boolean).join(" ");
  return `https://www.youtube.com/results?search_query=${encodeURIComponent(query)}`;
}

function castCard(member) {
  const link = element("a");
  link.target = "_blank";
  link.rel = "noopener";
  link.href = /^https:\/\/(pt|en)\.wikipedia\.org\/wiki\/.+/.test(member.wikipedia)
    ? member.wikipedia
    : `https://pt.wikipedia.org/wiki/Especial:Pesquisar?search=${encodeURIComponent(member.name)}&go=Go`;
  link.title = [member.name, member.character, "Wikipédia"].filter(Boolean).join(" · ");
  const portrait = element("span", member.name.slice(0, 1), "movie-detail-portrait");
  portrait.setAttribute("aria-hidden", "true");
  const source = tmdbImage(member.profile_path, "w185");
  if (source) {
    const photo = new Image();
    photo.alt = "";
    photo.loading = "lazy";
    photo.src = source;
    photo.addEventListener("error", () => photo.remove(), { once: true });
    portrait.append(photo);
  }
  link.append(portrait, element("strong", member.name), element("span", member.character));
  return link;
}

function reviewHeader(review) {
  const header = element("span", null, "review-header");
  header.append(element("strong", review.author || "Anônimo"));
  if (Number.isFinite(review.rating)) header.append(element("span", `★ ${decimal(review.rating)}`, "review-score"));
  const source = element("span", review.provider, "review-source");
  source.dataset.source = review.provider;
  if (review.via === "MDBList") source.title = `${review.provider} via MDBList`;
  header.append(source);
  return header;
}

function reviewCard(review) {
  const button = element("button");
  button.type = "button";
  button.setAttribute("aria-haspopup", "dialog");
  const content = review.content.replace(/(\*\*|__)(.+?)\1/g, "$2");
  button.append(reviewHeader(review), element("span", content, "review-content"));
  button.addEventListener("click", () => {
    reviewDialog.querySelector("#review-author").replaceChildren(reviewHeader(review));
    reviewDialog.querySelector(".review-content").textContent = content;
    reviewDialog.showModal();
    reviewDialog.querySelector(".review-body").scrollTop = 0;
  });
  return button;
}

// A mouse user can page through the same rows that swipe on touch screens.
for (const row of dialog.querySelectorAll(".detail-row, .movie-detail-ratings")) {
  const wrapper = element("div", null, "row-scroller");
  row.replaceWith(wrapper);
  wrapper.append(row);
  const label = row.getAttribute("aria-label") || row.closest("section").querySelector("h3").textContent;
  const arrows = [-1, 1].map((direction) => {
    const arrow = element("button", direction < 0 ? "‹" : "›", "row-arrow");
    arrow.type = "button";
    arrow.setAttribute("aria-label", `${direction < 0 ? "Voltar" : "Avançar"} em ${label}`);
    arrow.addEventListener("click", () => {
      row.scrollBy({ left: direction * row.clientWidth * 0.85, behavior: "smooth" });
    });
    wrapper.append(arrow);
    return arrow;
  });
  const update = () => {
    arrows[0].hidden = row.scrollLeft < 1;
    arrows[1].hidden = row.scrollLeft + row.clientWidth >= row.scrollWidth - 1;
  };
  row.addEventListener("scroll", update);
  new ResizeObserver(update).observe(row);
}

function setRow(selector, entries, render) {
  const row = select(selector);
  row.replaceChildren(...entries.map((entry) => {
    const card = element("li");
    card.append(render(entry));
    return card;
  }));
  row.scrollLeft = 0;
}

export function showMovieDetails(item, trigger) {
  const details = item.details ?? {};
  setArtwork(item, details);
  setMetadata(item, details);
  setRatings(item, details);
  select("[data-trailer]").href = trailerUrl(item, details);
  setRow(".movie-detail-cast ul", details.cast ?? [], castCard);
  setRow(".movie-detail-reviews ul", details.reviews ?? [], reviewCard);
  dialog.showModal();
  select(".movie-detail-body").scrollTop = 0;
  dialog.addEventListener("close", () => trigger.focus({ preventScroll: true }), { once: true });
}

for (const modal of [dialog, reviewDialog]) {
  modal.addEventListener("click", (event) => {
    if (event.target === modal) modal.close();
  });
}
