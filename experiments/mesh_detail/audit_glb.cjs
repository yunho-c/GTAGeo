// SPDX-License-Identifier: GPL-3.0-or-later
// Run the Khronos validator on self-contained files only.
const fs = require("node:fs")
const validator = require("gltf-validator")

async function audit(paths) {
    if (!paths.length) throw new Error("Supply one or more GLB paths")
    for (const path of paths) {
        const bytes = fs.readFileSync(path)
        const report = await validator.validateBytes(bytes, { maxIssues: 5000 })
        fs.writeFileSync(path + ".audit.json", JSON.stringify(report, null, 2))
        const { numErrors, numWarnings, numInfos } = report.issues
        console.log(path, { numErrors, numWarnings, numInfos })
        if (numErrors || numWarnings) process.exitCode = 1
    }
}

audit(process.argv.slice(2)).catch(error => {
    console.error(error)
    process.exitCode = 1
})
