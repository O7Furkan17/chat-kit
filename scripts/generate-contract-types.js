// Generates the contract's TypeScript types for @tack-kit/core from the JSON
// Schema that the Python models export.
//
// Usage: node scripts/generate-contract-types.js [--check]
//
// With --check, nothing is written and the process exits with status 1 when
// the committed file differs from what the schema produces.

import { readFile, writeFile } from 'node:fs/promises';
import { dirname, relative } from 'node:path';
import process from 'node:process';
import { URL, fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

import { compile } from 'json-schema-to-typescript';
import { format, resolveConfig } from 'prettier';

const root = fileURLToPath(new URL('..', import.meta.url));
const schemaPath = fileURLToPath(
  new URL('../contract/schema/contract.schema.json', import.meta.url),
);
const outputPath = fileURLToPath(
  new URL('../typescript/core/src/contract.gen.ts', import.meta.url),
);

const ROOT_NAME = 'TackKitContract';
const ID_PATTERN = /^urn:tack-kit:contract:(\d+\.\d+\.\d+)$/;

const HEADER = `// This file is generated from contract/schema/contract.schema.json by
// scripts/generate-contract-types.js. Do not edit it by hand: change the models
// in python/src/tack_kit/contract/ and run \`pnpm contract:generate\`.
`;

const { values: flags } = parseArgs({
  options: { check: { type: 'boolean', default: false } },
});

const schema = JSON.parse(await readFile(schemaPath, 'utf8'));
const version = ID_PATTERN.exec(schema.$id)?.[1];
if (version === undefined) {
  throw new Error(`unexpected schema $id: ${String(schema.$id)}`);
}

for (const definition of Object.values(schema.$defs)) {
  // json2ts turns a closed object without properties into `{}`, which in
  // TypeScript accepts any non-null value. Record<string, never> keeps the
  // "exactly {}" meaning the schema states.
  if (
    definition.type === 'object' &&
    definition.additionalProperties === false &&
    Object.keys(definition.properties ?? {}).length === 0
  ) {
    definition.tsType = 'Record<string, never>';
  }
}

// The root's description tells schema users which definition to validate
// against; on the TypeScript side there is no root type for it to describe.
const compiledSchema = { ...schema };
delete compiledSchema.description;

const generated = await compile(compiledSchema, ROOT_NAME, {
  bannerComment: '',
  cwd: dirname(schemaPath),
  // The repository's Prettier formats the result below, so the output follows
  // the same style as hand-written code.
  format: false,
  // The root is only a container for $defs; this emits every definition.
  unreachableDefinitions: true,
  additionalProperties: false,
  // Without this, a bounded array becomes a union of tuples, one per length.
  maxItems: -1,
});

const prettierOptions = {
  ...(await resolveConfig(outputPath)),
  filepath: outputPath,
};

// Formatting first gives the clean-up below one predictable layout to match.
const body = stripRootArtifacts(await format(generated, prettierOptions));

const versionDeclaration = `/**
 * The contract version these types describe. A server reports the version it
 * speaks in the \`contract\` field of {@link Health}.
 */
export const CONTRACT_VERSION = '${version}';
`;

const source = await format(
  `${HEADER}\n${versionDeclaration}\n${body}`,
  prettierOptions,
);

const displayPath = relative(root, outputPath);
if (flags.check) {
  const current = await readFile(outputPath, 'utf8').catch((error) => {
    if (isNotFound(error)) return undefined;
    throw error;
  });
  if (current !== source) {
    process.stderr.write(
      `${displayPath} is out of date; run pnpm contract:generate\n`,
    );
    process.exitCode = 1;
  }
} else {
  await writeFile(outputPath, source);
}

/**
 * Removes what json2ts emits for the schema's root, which is not a wire type:
 * the empty root interface and the note it adds to every definition's
 * comment.
 *
 * @param code - The json2ts output.
 * @returns The output without the root's artifacts.
 */
function stripRootArtifacts(code) {
  const rootInterface = `export interface ${ROOT_NAME} {}\n`;
  if (!code.includes(rootInterface)) {
    // A json2ts upgrade changed its output; fail rather than ship the root.
    throw new Error(`json2ts output has no empty ${ROOT_NAME} interface`);
  }
  const note = `This interface was referenced by \`${ROOT_NAME}\`'s JSON-Schema\n \\* via the \`definition\` "\\w+"\\.`;
  return code
    .replace(rootInterface, '')
    .replace(new RegExp(`/\\*\\*\\n \\* ${note}\\n \\*/\\n`, 'g'), '')
    .replace(new RegExp(`\\n \\*\\n \\* ${note}`, 'g'), '');
}

/**
 * Tells whether a file system error means the file does not exist.
 *
 * @param error - A rejection from a file system call.
 * @returns Whether the error is ENOENT.
 */
function isNotFound(error) {
  return error instanceof Error && 'code' in error && error.code === 'ENOENT';
}
