import { build } from "esbuild";
import { copyFile, readFile, readdir, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

process.chdir(fileURLToPath(new URL(".", import.meta.url)));
const web = "../src/kaggle_extend_api/web";
const { metafile } = await build({
  absWorkingDir: process.cwd(),
  entryPoints: ["src/main.jsx"],
  bundle: true,
  external: ["/vendor/*.woff2"],
  minify: true,
  outfile: web + "/console.js",
  jsx: "automatic",
  metafile: true,
  legalComments: "eof",
});

const packages = new Set();
for (const input of Object.keys(metafile.inputs)) {
  if (!input.includes("node_modules/")) continue;
  let directory = dirname(resolve(input));
  while (directory.includes("/node_modules/")) {
    try {
      const manifest = JSON.parse(
        await readFile(join(directory, "package.json"), "utf8"),
      );
      if (manifest.name && manifest.version) {
        packages.add(directory);
        break;
      }
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
    }
    directory = dirname(directory);
  }
}
const notices = [];
for (const directory of [...packages].sort()) {
  const { name, version, license } = JSON.parse(
    await readFile(join(directory, "package.json")),
  );
  const files = (await readdir(directory)).filter((file) =>
    /^(licen[sc]e|notice|copying)(\b|_)/i.test(file),
  );
  if (!files.length) {
    notices.push(
      name + " " + version + " · " + (license ?? "See package metadata"),
    );
    continue;
  }
  for (const file of files.sort()) {
    notices.push(
      name +
        " " +
        version +
        " · " +
        file +
        "\n\n" +
        (await readFile(join(directory, file), "utf8")),
    );
  }
}
await writeFile(
  web + "/vendor/console-NOTICES.txt",
  notices.join("\n\n" + "-".repeat(72) + "\n\n"),
);

const inter = "node_modules/@fontsource-variable/inter";
for (const language of ["latin", "latin-ext", "vietnamese"]) {
  await copyFile(
    inter + "/files/inter-" + language + "-wght-normal.woff2",
    web + "/vendor/inter-" + language + ".woff2",
  );
}
await copyFile(inter + "/LICENSE", web + "/vendor/inter-LICENSE");
