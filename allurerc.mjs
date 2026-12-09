// Allure 3 report config, read by `npx allure generate` in run_tests.cmd.
// Allure 3 runs on Node (pinned in package.json), so no Java is needed.
import { defineConfig } from "allure";

export default defineConfig({
  name: "MPPA Automation",
  output: "reports/allure-report",
  // One line per run, kept across runs: feeds the report's history and flaky marks, and
  // scripts/sync_allure_to_notion.py's flakiness count.
  historyPath: "reports/allure-history.jsonl",
  historyLimit: 30,
  plugins: {
    awesome: {
      options: {
        reportName: "MPPA Automation",
        // The whole report in one index.html that opens from disk (no server needed).
        singleFile: true,
        reportLanguage: "en",
      },
    },
  },
});
