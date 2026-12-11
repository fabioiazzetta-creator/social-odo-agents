// Minimal Bun server for the ODO dashboard module.
// Serves the static page and a /api/odo endpoint that renders the latest
// "ODO - YYYY-MM-DD" section of the Notion ODO log page.
// Env required: NOTION_INTEGRATION_TOKEN, NOTION_ODO_PAGE_ID.

const NOTION_API = "https://api.notion.com/v1";
const token = process.env.NOTION_INTEGRATION_TOKEN || "";
const pageId = process.env.NOTION_ODO_PAGE_ID || "4336ba59-a7fe-81ec-8373-ea5f2cfb17f2";
const NOTION_VERSION = "2022-06-28";

async function latestOdoSection(): Promise<any> {
  const resp = await fetch(`${NOTION_API}/blocks/${pageId}/children?page_size=100`, {
    headers: { Authorization: `Bearer ${token}`, "Notion-Version": NOTION_VERSION },
  });
  if (!resp.ok) return { error: `Notion ${resp.status}` };
  const data = await resp.json();
  const blocks = data.results || [];
  // Find the last heading_2 starting with "ODO - "
  let start = -1;
  for (let i = blocks.length - 1; i >= 0; i--) {
    const b = blocks[i];
    if (b.type === "heading_2") {
      const text = (b.heading_2?.rich_text || []).map((t: any) => t.plain_text).join("");
      if (text.startsWith("ODO - ")) { start = i; break; }
    }
  }
  if (start === -1) return { error: "No ODO section found" };
  const section = blocks.slice(start);
  const items: any[] = [];
  let current: any = null;
  for (const b of section) {
    const type = b.type;
    const rich = (b[type]?.rich_text || []).map((t: any) => t.plain_text).join("");
    if (type === "heading_2" && current) { items.push(current); current = null; }
    if (type === "heading_2") { current = { heading: rich, lines: [] }; continue; }
    if (type === "heading_3" && current) { items.push(current); current = { heading: rich, lines: [] }; continue; }
    if ((type === "bulleted_list_item" || type === "paragraph") && current) current.lines.push(rich);
  }
  if (current) items.push(current);
  return { section: items };
}

Bun.serve({
  port: Number(process.env.PORT || 3000),
  async fetch(req) {
    const url = new URL(req.url);
    if (url.pathname === "/api/odo") {
      return Response.json(await latestOdoSection());
    }
    if (url.pathname === "/" || url.pathname === "/index.html") {
      const html = await Bun.file("public/index.html").text();
      return new Response(html, { headers: { "Content-Type": "text/html" } });
    }
    const file = Bun.file(`public${url.pathname}`);
    if (await file.exists()) return new Response(file);
    return new Response("Not found", { status: 404 });
  },
});
