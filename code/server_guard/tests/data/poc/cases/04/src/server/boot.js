const express = require("express");

const app = express();
const logLevel = process.env.LOG_LEVEL || "info";

app.get("/health", (req, res) => res.json({ status: "ok" }));

app.listen(4100);
