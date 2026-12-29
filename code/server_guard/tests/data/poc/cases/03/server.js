const express = require("express");

const PORT = 3200;
const logLevel = process.env.LOG_LEVEL || "info";
const menus = [
  { id: 1, name: "americano" },
  { id: 2, name: "latte" },
];

const app = express();

app.get("/health", (req, res) => res.json({ status: "ok" }));
app.get("/menus", (req, res) => res.json(menus));

app.listen(PORT, () => {
  if (logLevel !== "silent") console.log(`listening on ${PORT}`);
});
