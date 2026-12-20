import { readFile, readdir, writeFile } from "node:fs/promises";
import { resolve, join } from "node:path";
import { fileURLToPath } from "node:url";

const packageDirectory = fileURLToPath(new URL("../", import.meta.url));
const outputDirectory = resolve(packageDirectory, "../../resources/note_editor");
const lock = JSON.parse(await readFile(join(packageDirectory, "package-lock.json"), "utf8"));
const entries = Object.entries(lock.packages)
  .filter(([path, metadata]) => path.startsWith("node_modules/") && !metadata.dev)
  .sort(([left], [right]) => left.localeCompare(right));

const licenseSections = [];
for (const [packagePath, metadata] of entries) {
  const directory = resolve(packageDirectory, packagePath);
  const files = await readdir(directory).catch(() => []);
  const licenseFile = files.find((name) => /^(?:LICENSE|LICENCE|COPYING)(?:[._-].*)?$/i.test(name));
  const label = `${packagePath.slice("node_modules/".length)} ${metadata.version}`;
  const licenseText = licenseFile
    ? await readFile(join(directory, licenseFile), "utf8")
    : `License: ${metadata.license || "See package metadata"}\nLicense text was not included in the package directory.`;
  licenseSections.push(`## ${label}\n\n${licenseText.trim()}`);
}

await writeFile(
  join(outputDirectory, "THIRD_PARTY_LICENSES.md"),
  `# Third-party licenses\n\n${licenseSections.join("\n\n---\n\n")}\n`,
  "utf8",
);
