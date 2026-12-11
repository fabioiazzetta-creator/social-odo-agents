async function load() {
  const board = document.getElementById("board");
  const meta = document.getElementById("meta");
  try {
    const resp = await fetch("/api/odo");
    const data = await resp.json();
    if (data.error) {
      meta.textContent = "Erreur: " + data.error;
      return;
    }
    const section = data.section || [];
    meta.textContent = section.length
      ? "Dernier log: " + (section[0].heading || "ODO")
      : "Aucun log trouve.";
    board.innerHTML = "";
    for (const part of section) {
      const col = document.createElement("section");
      col.className = "col";
      const h = document.createElement("h2");
      h.textContent = part.heading || "";
      col.appendChild(h);
      const ul = document.createElement("ul");
      for (const line of part.lines || []) {
        const li = document.createElement("li");
        li.textContent = line;
        ul.appendChild(li);
      }
      col.appendChild(ul);
      board.appendChild(col);
    }
  } catch (e) {
    meta.textContent = "Erreur de chargement: " + e;
  }
}

load();
setInterval(load, 5 * 60 * 1000);
