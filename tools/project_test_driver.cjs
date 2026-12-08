// The Windows AppContainer and job enclose this entire process.
const strict = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {createRequire} = require("node:module");
const input = JSON.parse(fs.readFileSync(path.join(__dirname, "case.json"), "utf8"));
const checks = [];
const pending = [];
function checked(method) {
    return (...args) => {
        const result = strict[method](...args);
        if (result && typeof result.then === "function") {
            const promise = result.then(() => checks.push(method));
            pending.push(promise);
            return promise;
        }
        checks.push(method);
        return result;
    };
}
const assert = checked("ok");
for (const name of ["ok", "equal", "strictEqual", "notEqual", "notStrictEqual", "deepEqual",
    "deepStrictEqual", "notDeepStrictEqual", "throws", "doesNotThrow", "rejects", "doesNotReject",
    "match", "doesNotMatch", "ifError", "fail"]) {
    assert[name] = checked(name);
}
const projectRequire = createRequire(path.join(process.cwd(), "workspace_test.cjs"));
async function main() {
    const AsyncFunction = (async () => {}).constructor;
    await new AsyncFunction("require", "assert", "TEST_TMP", "__dirname", input.script)(
        projectRequire, assert, path.join(__dirname, "..", "scratch"), process.cwd());
    await Promise.all(pending);
    if (!checks.length) throw new Error("测试没有执行提供的 assert 断言");
    process.stdout.write(input.marker + JSON.stringify(checks.slice(0, 16)) + "\n");
}
main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
