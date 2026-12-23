const dialog = document.querySelector("#movie-detail");
const select = (selector) => dialog.querySelector(selector);
const backdrop = select(".movie-detail-backdrop");
const player = select(".movie-detail-player");
const imdb = select("[data-imdb-trailer]");
const youtube = select("[data-youtube-trailer]");
const formatScore = new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
let opener;
let youtubeId;

function text(selector, value) {
  const element = select(selector);
  element.textContent = value;
  element.hidden = !value;
}

function tmdbImage(path, size) {
  return /^\/[\w.-]+\.(?:jpe?g|png|webp)$/i.test(path ?? "") ? `https://image.tmdb.org/t/p/${size}${path}` : "";
}

backdrop.addEventListener("error", () => { backdrop.hidden = true; });

function setCast(cast) {
  const section = select(".movie-detail-cast");
  section.hidden = !cast.length;
  select(".movie-detail-cast ul").replaceChildren(
    ...cast.map((member) => {
      const card = document.createElement("li");
      const portrait = document.createElement("span");
      portrait.className = "movie-detail-portrait";
      portrait.setAttribute("aria-hidden", "true");
      portrait.textContent = member.name.slice(0, 1);
      const source = tmdbImage(member.profile_path, "w185");
      if (source) {
        const photo = document.createElement("img");
        photo.alt = "";
        photo.src = source;
        photo.loading = "lazy";
        photo.addEventListener("error", () => photo.remove(), { once: true });
        portrait.append(photo);
      }
      const name = document.createElement("strong");
      name.textContent = member.name;
      const role = document.createElement("span");
      role.textContent = member.character;
      card.append(portrait, name, role);
      return card;
    }),
  );
}

export function showMovieDetails(item, trigger) {
  const details = item.details ?? {};
  opener = trigger;
  player.replaceChildren();
  player.hidden = true;
  const backdropUrl = tmdbImage(details.backdrop_path, "w1280") || item.poster;
  backdrop.hidden = !backdropUrl;
  if (backdropUrl) backdrop.src = backdropUrl;
  else backdrop.removeAttribute("src");
  text("#movie-detail-title", item.title);
  const year = item.year ?? (item.label === "premiere" ? item.date?.slice(0, 4) : null);
  text(".movie-detail-meta", [year, details.certification, details.runtime && `${details.runtime} min`,
    ...(details.genres ?? [])].filter(Boolean).join(" · "));
  const scoreSource = item.score_source === "imdb" ? "IMDb" : "TMDB";
  text(".movie-detail-score", item.score == null ? "" : `${formatScore.format(item.score)} ${scoreSource}`);
  text(".movie-detail-overview", details.overview ?? "");
  text(".movie-detail-credits", [
    details.directors?.length && `Direção: ${details.directors.join(", ")}`,
    details.studios?.length && `Estúdio: ${details.studios.join(", ")}`,
  ].filter(Boolean).join(" · "));
  setCast(details.cast ?? []);

  const imdbTitle = item.links.imdb?.match(/^https:\/\/www\.imdb\.com\/title\/(tt\d+)\/$/)?.[1];
  imdb.hidden = !imdbTitle;
  if (imdbTitle) imdb.href = `https://www.imdb.com/title/${imdbTitle}/videogallery/`;
  else imdb.removeAttribute("href");
  youtube.classList.toggle("primary", !imdbTitle);
  youtubeId = /^[\w-]{11}$/.test(details.youtube_trailer ?? "") ? details.youtube_trailer : null;
  const search = `${item.title} ${year ?? ""} trailer oficial`.trim();
  youtube.href = youtubeId
    ? `https://www.youtube.com/watch?v=${youtubeId}`
    : `https://www.youtube.com/results?search_query=${encodeURIComponent(search)}`;
  youtube.textContent = youtubeId ? "Trailer no YouTube" : "Buscar trailer no YouTube ↗";
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}

youtube.addEventListener("click", (event) => {
  if (!youtubeId || !player.hidden || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const iframe = document.createElement("iframe");
  iframe.src = `https://www.youtube-nocookie.com/embed/${youtubeId}?autoplay=1`;
  iframe.title = "Trailer no YouTube";
  iframe.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
  iframe.allowFullscreen = true;
  player.replaceChildren(iframe);
  player.hidden = false;
  youtube.textContent = "Abrir no YouTube ↗";
  player.scrollIntoView({ block: "nearest" });
});

dialog.addEventListener("click", (event) => {
  if (event.target === dialog) dialog.close();
});
dialog.addEventListener("close", () => {
  if (dialog.open) return;
  player.replaceChildren();
  player.hidden = true;
  opener?.focus();
});
