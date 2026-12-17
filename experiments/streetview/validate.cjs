// SPDX-License-Identifier: GPL-3.0-or-later
const fs = require("node:fs")
const validator = require("gltf-validator")

async function validate(path) {
  const bytes = fs.readFileSync(path)
  const { images, buffers } = JSON.parse(bytes.subarray(20, 20 + bytes.readUInt32LE(12)))
  if ([...images, ...buffers].some(entry => entry.uri)) throw Error("External GLB dependency")
  const { issues } = await validator.validateBytes(bytes)
  if (issues.numErrors || issues.numWarnings) {
    throw Error(JSON.stringify(issues.messages.filter(m => m.severity <= 1).slice(0, 3)))
  }
  console.log(JSON.stringify({ images: images.length, errors: issues.numErrors, warnings: issues.numWarnings }))
}

validate(process.argv[2]).catch(error => {
  console.error(error)
  process.exitCode = 1
})
