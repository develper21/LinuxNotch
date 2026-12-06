const menuToggle = document.querySelector(".menu-toggle");
const primaryNav = document.querySelector(".primary-nav");

function closeMenu() {
  menuToggle?.setAttribute("aria-expanded", "false");
  primaryNav?.classList.remove("is-open");
}

menuToggle?.addEventListener("click", () => {
  const isOpen = menuToggle.getAttribute("aria-expanded") === "true";
  menuToggle.setAttribute("aria-expanded", String(!isOpen));
  primaryNav?.classList.toggle("is-open", !isOpen);
});

primaryNav?.querySelectorAll("a").forEach((link) => {
  link.addEventListener("click", closeMenu);
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeMenu();
});

const installTabs = [...document.querySelectorAll(".install-tab")];
const installPanel = document.querySelector("#install-panel");
const installCommand = document.querySelector("#install-command");
const copyButton = document.querySelector("#copy-command");
const installOptions = {
  debian: {
    label: "tab-debian",
    command: "# Download the latest .deb from Releases\nsudo apt install ./linux-notch_*.deb",
  },
  source: {
    label: "tab-source",
    command: "git clone https://github.com/develper21/LinuxNotch.git\ncd LinuxNotch\nsudo bash packaging/install.sh",
  },
};

installTabs.forEach((tab, index) => {
  tab.addEventListener("click", () => {
    const option = installOptions[tab.dataset.install];
    if (!option || !installCommand || !installPanel) return;

    installTabs.forEach((item) => {
      const selected = item === tab;
      item.classList.toggle("is-active", selected);
      item.setAttribute("aria-selected", String(selected));
      item.tabIndex = selected ? 0 : -1;
    });
    installCommand.textContent = option.command;
    installPanel.setAttribute("aria-labelledby", option.label);
    copyButton?.classList.remove("is-copied");
    if (copyButton) copyButton.querySelector("span").textContent = "Copy command";
  });

  tab.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const direction = event.key === "ArrowRight" ? 1 : -1;
    const next = installTabs[(index + direction + installTabs.length) % installTabs.length];
    next.focus();
    next.click();
  });
});

copyButton?.addEventListener("click", async () => {
  const command = installCommand?.textContent ?? "";
  if (!command) return;

  try {
    await navigator.clipboard.writeText(command);
  } catch {
    const temporary = document.createElement("textarea");
    temporary.value = command;
    temporary.setAttribute("readonly", "");
    temporary.style.position = "fixed";
    temporary.style.opacity = "0";
    document.body.append(temporary);
    temporary.select();
    const copied = document.execCommand("copy");
    temporary.remove();
    if (!copied) {
      copyButton.querySelector("span").textContent = "Select and copy";
      return;
    }
  }

  copyButton.classList.add("is-copied");
  copyButton.querySelector("span").textContent = "Copied";
  window.setTimeout(() => {
    copyButton.classList.remove("is-copied");
    copyButton.querySelector("span").textContent = "Copy command";
  }, 1800);
});

const playButton = document.querySelector(".island-play");
const equalizer = document.querySelector(".island-equalizer");

playButton?.addEventListener("click", () => {
  const playing = playButton.getAttribute("aria-pressed") === "true";
  playButton.setAttribute("aria-pressed", String(!playing));
  playButton.setAttribute("aria-label", playing ? "Play preview" : "Pause preview");
  if (equalizer) equalizer.classList.toggle("is-paused", playing);
});

const currentYear = document.querySelector("#current-year");
if (currentYear) currentYear.textContent = String(new Date().getFullYear());

document.documentElement.classList.add("js-ready");
const revealItems = document.querySelectorAll(
  ".feature-card, .experience-copy, .experience-visual, .principles-grid article, .install-card, .faq-list details",
);

if ("IntersectionObserver" in window) {
  const revealObserver = new IntersectionObserver((entries, observer) => {
    entries.forEach((entry) => {
      if (!entry.isIntersecting) return;
      entry.target.classList.add("is-visible");
      observer.unobserve(entry.target);
    });
  }, { threshold: 0.1 });

  revealItems.forEach((item) => {
    item.setAttribute("data-reveal", "");
    revealObserver.observe(item);
  });
} else {
  revealItems.forEach((item) => item.classList.add("is-visible"));
}
