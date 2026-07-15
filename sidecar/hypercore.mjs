#!/usr/bin/env node
/**
 * Real Hypercore JSON boundary for Hapa Language selective peer replication.
 *
 * Each origin has catalog, Card-bundle, optional media, and receipt-only lineage
 * cores. Block zero is a signed declaration; later blocks are signed Hapa events.
 * Direct TCP is used for deterministic isolated loopback tests.  Hypercore's
 * Noise/protomux replication stream still authenticates every sparse block.
 */

import Hypercore from "hypercore";
import Hyperswarm from "hyperswarm";
import {
  createHash,
  createPrivateKey,
  createPublicKey,
  generateKeyPairSync,
  sign as edSign,
  verify as edVerify,
} from "node:crypto";
import {
  chmodSync,
  existsSync,
  lstatSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import net from "node:net";
import { createRequire } from "node:module";
import { dirname, isAbsolute, relative, resolve, sep } from "node:path";
import process from "node:process";
import { TextDecoder } from "node:util";

const require = createRequire(import.meta.url);
const STRICT_UTF8 = new TextDecoder("utf-8", { fatal: true });
const RAW_JSON_VALUE = Symbol("hapa.raw-json-value");
const HYPERCORE_VERSION = require("hypercore/package.json").version;
const HYPERSWARM_VERSION = require("hyperswarm/package.json").version;
const PROTOCOL = "hapa.language.hypercore-sidecar.v1";
const FEED_SCHEMA = "hapa.language.hypercore-feed.v1";
const REGISTRY_SCHEMA = "hapa.language.hypercore-registry.v1";
const EVENT_SCHEMA = "hapa.language.v1";
const LINEAGE_PUBLIC_IDENTIFIER_PATTERN = "^(?![\\u0020\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff]*(?![\\s\\S]))[^\\u0000-\\u001f\\u007f-\\u009f\\ud800-\\udfff]+(?![\\s\\S])";
const LINEAGE_OPAQUE_IDENTIFIER_PATTERN = "^[A-Za-z0-9][A-Za-z0-9:._/-]*(?![\\s\\S])";
const LINEAGE_PUBLIC_IDENTIFIER = new RegExp(LINEAGE_PUBLIC_IDENTIFIER_PATTERN, "u");
const LINEAGE_OPAQUE_IDENTIFIER = new RegExp(LINEAGE_OPAQUE_IDENTIFIER_PATTERN, "u");
const FEED_EVENT_CONTRACTS = Object.freeze({
  catalog: Object.freeze({
    eventType: "peer.catalog.published",
    aggregateType: "peer_catalog",
    payloadKind: "catalog",
    payloadSchema: "hapa.language.peer-catalog.v1",
  }),
  bundle: Object.freeze({
    eventType: "peer.card_bundle.published",
    aggregateType: "card_bundle",
    payloadKind: "card_bundle",
    payloadSchema: "hapa.language.peer-card-bundle.v1",
  }),
  media: Object.freeze({
    eventType: "peer.media.published",
    aggregateType: "media",
    payloadKind: "media",
    payloadSchema: "hapa.language.peer-media.v1",
  }),
  lineage: Object.freeze({
    eventType: "peer.artifact_lineage.published",
    aggregateType: "artifact_lineage",
    payloadKind: "artifact_lineage",
    payloadSchema: "hapa.language.artifact-lineage.v1",
  }),
});
const GENESIS_DIGEST = "0".repeat(64);
const ALLOWED_FEED_TYPES = new Set(["catalog", "bundle", "media", "lineage"]);
const EVENT_FIELDS = new Set([
  "event_id",
  "event_type",
  "aggregate_id",
  "aggregate_type",
  "aggregate_version",
  "feed_id",
  "feed_sequence",
  "previous_digest",
  "payload_digest",
  "actor_id",
  "actor_pseudonym",
  "correlation_id",
  "causation_id",
  "privacy_class",
  "export_class",
  "occurred_at",
  "schema_version",
  "key_id",
  "payload",
  "extensions",
  "digest",
  "signature",
  "signature_status",
]);
const PRIVATE_CANARY_PREFIX = "HAPA_PRIVATE_CANARY_";
const PROHIBITED_PUBLIC_KEYS = new Set([
  "biometric_template",
  "camera_recording",
  "hesitation_pattern",
  "learner_email",
  "learner_id",
  "learner_profile",
  "mastery_evidence",
  "microphone_recording",
  "private_note",
  "private_notes",
  "raw_attempt",
  "raw_audio",
  "raw_transcript",
  "raw_video",
  "recording_bytes",
  "sensitive_attribute",
  "voiceprint",
]);

function codedError(code, message, details = undefined) {
  const error = new Error(message);
  error.code = code;
  if (details !== undefined) error.details = details;
  return error;
}

function entryExists(path) {
  try {
    lstatSync(path);
    return true;
  } catch (error) {
    if (error?.code === "ENOENT") return false;
    throw error;
  }
}

function canonical(value) {
  if (value === null) return "null";
  if (typeof value === "string" || typeof value === "boolean") {
    return JSON.stringify(value);
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw codedError("invalid_json", "non-finite number denied");
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`)
      .join(",")}}`;
  }
  throw codedError("invalid_json", "value is not canonical JSON");
}

function compareUnicodeCodePoints(left, right) {
  const leftPoints = Array.from(left, (value) => value.codePointAt(0));
  const rightPoints = Array.from(right, (value) => value.codePointAt(0));
  const length = Math.min(leftPoints.length, rightPoints.length);
  for (let index = 0; index < length; index += 1) {
    if (leftPoints[index] !== rightPoints[index]) return leftPoints[index] - rightPoints[index];
  }
  return leftPoints.length - rightPoints.length;
}

function pythonFloatCanonical(value) {
  if (!Number.isFinite(value)) throw codedError("invalid_json", "non-finite number denied");
  const negative = value < 0 || Object.is(value, -0);
  const absolute = Math.abs(value);
  if (absolute === 0) return negative ? "-0.0" : "0.0";

  const [mantissa, exponentText] = absolute.toExponential().split("e");
  const digits = mantissa.replace(".", "");
  const exponent = Number.parseInt(exponentText, 10);
  let body;
  // CPython's shortest float representation uses fixed notation for this
  // exponent window and scientific notation outside it.
  if (exponent >= -4 && exponent < 16) {
    const decimalPosition = exponent + 1;
    if (decimalPosition <= 0) {
      body = `0.${"0".repeat(-decimalPosition)}${digits}`;
    } else if (decimalPosition >= digits.length) {
      body = `${digits}${"0".repeat(decimalPosition - digits.length)}.0`;
    } else {
      body = `${digits.slice(0, decimalPosition)}.${digits.slice(decimalPosition)}`;
    }
  } else {
    const scientificMantissa =
      digits.length === 1 ? digits : `${digits[0]}.${digits.slice(1)}`;
    const exponentSign = exponent >= 0 ? "+" : "-";
    body = `${scientificMantissa}e${exponentSign}${String(Math.abs(exponent)).padStart(2, "0")}`;
  }
  return negative ? `-${body}` : body;
}

function pythonNumberCanonical(token) {
  if (!/[.eE]/.test(token)) {
    try {
      return BigInt(token).toString();
    } catch {
      throw codedError("invalid_json", "invalid JSON integer");
    }
  }
  return pythonFloatCanonical(Number(token));
}

// Parse once without materializing an object with last-member-wins semantics.
// The returned string mirrors hapa_language.events.canonical_json while the
// number token still tells us whether Python decoded it as int or float.
function assertNoDuplicateJsonMembers(raw) {
  const text = String(raw);
  let index = 0;

  function assertUnicodeScalars(value) {
    for (let offset = 0; offset < value.length; offset += 1) {
      const codeUnit = value.charCodeAt(offset);
      if (codeUnit >= 0xd800 && codeUnit <= 0xdbff) {
        const next = value.charCodeAt(offset + 1);
        if (!(next >= 0xdc00 && next <= 0xdfff)) {
          throw codedError(
            "invalid_unicode_scalar",
            "JSON strings cannot contain an unpaired high surrogate",
          );
        }
        offset += 1;
      } else if (codeUnit >= 0xdc00 && codeUnit <= 0xdfff) {
        throw codedError(
          "invalid_unicode_scalar",
          "JSON strings cannot contain an unpaired low surrogate",
        );
      }
    }
    return value;
  }

  function skipWhitespace() {
    while (index < text.length && /\s/.test(text[index])) index += 1;
  }

  function parseString() {
    if (text[index] !== '"') throw codedError("invalid_json", "expected a JSON string");
    const start = index;
    index += 1;
    let escaped = false;
    while (index < text.length) {
      const char = text[index++];
      if (escaped) {
        escaped = false;
        continue;
      }
      if (char === "\\") {
        escaped = true;
        continue;
      }
      if (char === '"') {
        try {
          return assertUnicodeScalars(JSON.parse(text.slice(start, index)));
        } catch (error) {
          if (error?.code === "invalid_unicode_scalar") throw error;
          throw codedError("invalid_json", "invalid JSON string escape");
        }
      }
      if (char.charCodeAt(0) < 0x20) throw codedError("invalid_json", "control character in JSON string");
    }
    throw codedError("invalid_json", "unterminated JSON string");
  }

  function parseValue(path, depth) {
    if (depth > 128) throw codedError("invalid_json", "JSON nesting limit exceeded");
    skipWhitespace();
    const char = text[index];
    if (char === "{") return parseObject(path, depth + 1);
    if (char === "[") return parseArray(path, depth + 1);
    if (char === '"') {
      return JSON.stringify(parseString());
    }
    const start = index;
    while (index < text.length && !/[\s,\]}]/.test(text[index])) index += 1;
    const token = text.slice(start, index);
    try {
      const primitive = JSON.parse(token);
      if (primitive !== null && typeof primitive === "object") throw new Error("not primitive");
      return typeof primitive === "number" ? pythonNumberCanonical(token) : token;
    } catch {
      throw codedError("invalid_json", `invalid JSON value at ${path}`);
    }
  }

  function parseObject(path, depth) {
    index += 1;
    skipWhitespace();
    const keys = new Set();
    if (text[index] === "}") {
      index += 1;
      return "{}";
    }
    const members = [];
    while (index < text.length) {
      skipWhitespace();
      const key = parseString();
      if (keys.has(key)) {
        throw codedError(
          "duplicate_json_member",
          `duplicate JSON member ${JSON.stringify(key)} at ${path}`,
          { path, key },
        );
      }
      keys.add(key);
      skipWhitespace();
      if (text[index++] !== ":") throw codedError("invalid_json", `missing colon at ${path}`);
      members.push({ key, value: parseValue(`${path}.${key}`, depth) });
      skipWhitespace();
      const separator = text[index++];
      if (separator === "}") {
        members.sort((left, right) => compareUnicodeCodePoints(left.key, right.key));
        return `{${members
          .map((member) => `${JSON.stringify(member.key)}:${member.value}`)
          .join(",")}}`;
      }
      if (separator !== ",") throw codedError("invalid_json", `invalid object separator at ${path}`);
    }
    throw codedError("invalid_json", `unterminated object at ${path}`);
  }

  function parseArray(path, depth) {
    index += 1;
    skipWhitespace();
    if (text[index] === "]") {
      index += 1;
      return "[]";
    }
    let item = 0;
    const items = [];
    while (index < text.length) {
      items.push(parseValue(`${path}[${item}]`, depth));
      item += 1;
      skipWhitespace();
      const separator = text[index++];
      if (separator === "]") return `[${items.join(",")}]`;
      if (separator !== ",") throw codedError("invalid_json", `invalid array separator at ${path}`);
    }
    throw codedError("invalid_json", `unterminated array at ${path}`);
  }

  const sharedCanonical = parseValue("$", 0);
  skipWhitespace();
  if (index !== text.length) throw codedError("invalid_json", "trailing bytes after JSON value");
  return sharedCanonical;
}

function sha256(value) {
  return createHash("sha256").update(value).digest("hex");
}

function rawJsonValue(raw) {
  return Object.freeze({ [RAW_JSON_VALUE]: raw });
}

function stringifyJsonValue(value, stack = new Set(), { arrayItem = false } = {}) {
  if (value && typeof value === "object" && Object.hasOwn(value, RAW_JSON_VALUE)) {
    return value[RAW_JSON_VALUE];
  }
  if (value === null) return "null";
  if (typeof value === "string" || typeof value === "boolean" || typeof value === "number") {
    return JSON.stringify(value);
  }
  if (["undefined", "function", "symbol"].includes(typeof value)) {
    return arrayItem ? "null" : undefined;
  }
  if (!value || typeof value !== "object") {
    throw codedError("invalid_json", "response is not JSON serializable");
  }
  if (stack.has(value)) throw codedError("invalid_json", "circular response denied");
  stack.add(value);
  let result;
  if (Array.isArray(value)) {
    result = `[${value
      .map((item) => stringifyJsonValue(item, stack, { arrayItem: true }))
      .join(",")}]`;
  } else {
    const members = [];
    for (const key of Object.keys(value)) {
      const encoded = stringifyJsonValue(value[key], stack);
      if (encoded !== undefined) members.push(`${JSON.stringify(key)}:${encoded}`);
    }
    result = `{${members.join(",")}}`;
  }
  stack.delete(value);
  return result;
}

function splitTopLevelMembers(raw) {
  const text = raw.trim();
  if (!text.startsWith("{") || !text.endsWith("}")) {
    throw codedError("invalid_event", "event bytes must contain one JSON object");
  }
  const body = text.slice(1, -1);
  if (!body) return [];
  const members = [];
  let start = 0;
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let index = 0; index < body.length; index += 1) {
    const char = body[index];
    if (inString) {
      if (escaped) escaped = false;
      else if (char === "\\") escaped = true;
      else if (char === '"') inString = false;
      continue;
    }
    if (char === '"') inString = true;
    else if (char === "{" || char === "[") depth += 1;
    else if (char === "}" || char === "]") depth -= 1;
    else if (char === "," && depth === 0) {
      members.push(body.slice(start, index));
      start = index + 1;
    }
    if (depth < 0) throw codedError("invalid_event", "malformed event JSON");
  }
  if (inString || depth !== 0) throw codedError("invalid_event", "malformed event JSON");
  members.push(body.slice(start));
  return members;
}

function memberParts(member) {
  let inString = false;
  let escaped = false;
  let depth = 0;
  for (let index = 0; index < member.length; index += 1) {
    const char = member[index];
    if (inString) {
      if (escaped) escaped = false;
      else if (char === "\\") escaped = true;
      else if (char === '"') inString = false;
      continue;
    }
    if (char === '"') inString = true;
    else if (char === "{" || char === "[") depth += 1;
    else if (char === "}" || char === "]") depth -= 1;
    else if (char === ":" && depth === 0) {
      let key;
      try {
        key = JSON.parse(member.slice(0, index).trim());
      } catch {
        throw codedError("invalid_event", "malformed top-level event key");
      }
      if (typeof key !== "string") throw codedError("invalid_event", "event keys must be strings");
      return { key, valueRaw: member.slice(index + 1), raw: member };
    }
  }
  throw codedError("invalid_event", "malformed top-level event member");
}

function unsignedCanonical(raw) {
  const excluded = new Set(["digest", "signature", "signature_status"]);
  const members = splitTopLevelMembers(raw)
    .map(memberParts)
    .filter((part) => !excluded.has(part.key));
  return `{${members.map((part) => part.raw).join(",")}}`;
}

function canonicalWithoutMembers(raw, excludedFields) {
  const excluded = new Set(excludedFields);
  const members = splitTopLevelMembers(raw)
    .map(memberParts)
    .filter((part) => !excluded.has(part.key));
  return `{${members.map((part) => part.raw).join(",")}}`;
}

function rawMemberValue(raw, wanted) {
  for (const part of splitTopLevelMembers(raw).map(memberParts)) {
    if (part.key === wanted) return part.valueRaw;
  }
  return null;
}

function scanPublic(value, path = "payload", violations = []) {
  if (Array.isArray(value)) {
    value.forEach((item, index) => scanPublic(item, `${path}[${index}]`, violations));
  } else if (value && typeof value === "object") {
    for (const [key, item] of Object.entries(value)) {
      const child = `${path}.${key}`;
      if (PROHIBITED_PUBLIC_KEYS.has(key.toLocaleLowerCase("en-US"))) {
        violations.push(`prohibited_private_field:${child}`);
      }
      scanPublic(item, child, violations);
    }
  } else if (typeof value === "string" && value.includes(PRIVATE_CANARY_PREFIX)) {
    violations.push(`private_canary:${path}`);
  }
  return [...new Set(violations)].sort();
}

function atomicWrite(path, data, mode = 0o600) {
  mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
  chmodSync(dirname(path), 0o700);
  const temporary = `${path}.tmp-${process.pid}-${Date.now()}`;
  try {
    writeFileSync(temporary, data, { encoding: "utf8", flag: "wx", mode });
    chmodSync(temporary, mode);
    renameSync(temporary, path);
    chmodSync(path, mode);
  } finally {
    if (existsSync(temporary)) rmSync(temporary, { force: true });
  }
}

function assertRegular(path, label) {
  if (!entryExists(path)) return;
  const stat = lstatSync(path);
  if (!stat.isFile() || stat.isSymbolicLink()) {
    throw codedError("unsafe_path", `${label} must be a regular file`);
  }
}

function statePaths(stateRoot) {
  const root = resolve(stateRoot);
  return {
    root,
    hyperRoot: resolve(root, "hypercore"),
    registryPath: resolve(root, "hypercore", "registry.json"),
    originRoot: resolve(root, "hypercore", "origin"),
    replicaRoot: resolve(root, "hypercore", "replicas"),
    identityRoot: resolve(root, "identity"),
    privatePath: resolve(root, "identity", "ed25519-private.pem"),
    publicPath: resolve(root, "identity", "ed25519-public.pem"),
  };
}

function isContained(root, candidate) {
  const rel = relative(root, candidate);
  return rel === "" || (!isAbsolute(rel) && rel !== ".." && !rel.startsWith(`..${sep}`));
}

function ensureStateRoot(paths) {
  if (entryExists(paths.root)) {
    const stat = lstatSync(paths.root);
    if (stat.isSymbolicLink() || !stat.isDirectory()) {
      throw codedError("unsafe_path", "state root must be a real directory, not a symlink");
    }
  } else {
    mkdirSync(paths.root, { recursive: true, mode: 0o700 });
  }
  if (!isContained(realpathSync(paths.root), realpathSync(paths.root))) {
    throw codedError("unsafe_path", "state root could not be resolved safely");
  }
}

function auditNoSymlinkTree(paths, path) {
  if (!entryExists(path)) return;
  const rootReal = realpathSync(paths.root);
  const stat = lstatSync(path);
  if (stat.isSymbolicLink()) throw codedError("unsafe_path", "symlinked state path denied");
  const pathReal = realpathSync(path);
  if (!isContained(rootReal, pathReal)) {
    throw codedError("unsafe_path", "state path resolves outside the state root");
  }
  if (!stat.isDirectory()) return;
  for (const name of readdirSync(path)) {
    auditNoSymlinkTree(paths, resolve(path, name));
  }
}

function assertContainedPath(paths, path, { auditTree = false } = {}) {
  const target = resolve(path);
  const lexical = relative(paths.root, target);
  if (isAbsolute(lexical) || lexical === ".." || lexical.startsWith(`..${sep}`)) {
    throw codedError("unsafe_path", "feed storage escaped the state root");
  }
  const rootReal = realpathSync(paths.root);
  let current = paths.root;
  const components = lexical ? lexical.split(sep).filter(Boolean) : [];
  for (const component of components) {
    current = resolve(current, component);
    if (!entryExists(current)) break;
    const stat = lstatSync(current);
    if (stat.isSymbolicLink()) throw codedError("unsafe_path", "symlinked state path denied");
    if (!isContained(rootReal, realpathSync(current))) {
      throw codedError("unsafe_path", "state path resolves outside the state root");
    }
  }
  if (auditTree && entryExists(target)) auditNoSymlinkTree(paths, target);
  return target;
}

function mkdirSafe(paths, path) {
  assertContainedPath(paths, path);
  mkdirSync(path, { recursive: true, mode: 0o700 });
  assertContainedPath(paths, path, { auditTree: true });
  chmodSync(path, 0o700);
}

function safeRelative(paths, path) {
  const target = assertContainedPath(paths, path, { auditTree: entryExists(path) });
  const rel = relative(paths.root, target);
  if (!rel) throw codedError("unsafe_path", "feed storage cannot equal the state root");
  return rel;
}

function ensureIdentity(paths) {
  mkdirSafe(paths, paths.identityRoot);
  assertContainedPath(paths, paths.privatePath);
  assertContainedPath(paths, paths.publicPath);
  assertRegular(paths.privatePath, "identity private key");
  assertRegular(paths.publicPath, "identity public key");
  const privateExists = entryExists(paths.privatePath);
  const publicExists = entryExists(paths.publicPath);
  if (privateExists !== publicExists) {
    throw codedError("incomplete_identity", "identity recovery required; one key file is missing");
  }
  if (!privateExists) {
    const { privateKey, publicKey } = generateKeyPairSync("ed25519");
    atomicWrite(paths.privatePath, privateKey.export({ type: "pkcs8", format: "pem" }));
    atomicWrite(paths.publicPath, publicKey.export({ type: "spki", format: "pem" }));
  }
  chmodSync(paths.privatePath, 0o600);
  chmodSync(paths.publicPath, 0o600);
  const publicKey = createPublicKey(readFileSync(paths.publicPath, "utf8"));
  const publicDer = publicKey.export({ type: "spki", format: "der" });
  const fingerprint = sha256(publicDer);
  return {
    privateKey: createPrivateKey(readFileSync(paths.privatePath, "utf8")),
    publicKey,
    publicKeyBase64: Buffer.from(publicDer).toString("base64"),
    keyId: `ed25519:sha256:${fingerprint}`,
    nodeId: `hapa:node:${fingerprint.slice(0, 32)}`,
  };
}

function emptyRegistry() {
  return { schema_version: REGISTRY_SCHEMA, feeds: [] };
}

function loadRegistry(paths) {
  assertContainedPath(paths, paths.registryPath);
  assertRegular(paths.registryPath, "Hypercore registry");
  if (!entryExists(paths.registryPath)) return emptyRegistry();
  let registry;
  try {
    const raw = readFileSync(paths.registryPath, "utf8");
    assertNoDuplicateJsonMembers(raw);
    registry = JSON.parse(raw);
  } catch {
    throw codedError("invalid_registry", "Hypercore registry is not valid JSON");
  }
  if (registry?.schema_version !== REGISTRY_SCHEMA || !Array.isArray(registry.feeds)) {
    throw codedError("invalid_registry", "unsupported Hypercore registry schema");
  }
  return registry;
}

function saveRegistry(paths, registry) {
  mkdirSafe(paths, paths.hyperRoot);
  assertContainedPath(paths, paths.registryPath);
  registry.feeds.sort((a, b) =>
    `${a.role}:${a.feed_id}:${a.feed_key}`.localeCompare(`${b.role}:${b.feed_id}:${b.feed_key}`),
  );
  atomicWrite(paths.registryPath, `${canonical(registry)}\n`);
}

function findRecord(registry, request, { role = null } = {}) {
  const candidates = registry.feeds.filter((record) => {
    if (role && record.role !== role) return false;
    if (request.feed_key && record.feed_key !== request.feed_key) return false;
    if (request.feed_id && record.feed_id !== request.feed_id) return false;
    return Boolean(request.feed_key || request.feed_id);
  });
  if (candidates.length !== 1) {
    throw codedError(
      candidates.length ? "ambiguous_feed" : "feed_not_found",
      candidates.length ? "feed selector is ambiguous" : "feed is not registered",
    );
  }
  return candidates[0];
}

function recordStorage(paths, record) {
  const absolute = resolve(paths.root, record.storage);
  assertContainedPath(paths, absolute, { auditTree: true });
  return absolute;
}

async function openRecord(paths, record) {
  const core = new Hypercore(recordStorage(paths, record), Buffer.from(record.feed_key, "hex"), {
    createIfMissing: false,
  });
  await core.ready();
  if (core.key.toString("hex") !== record.feed_key) {
    await core.close();
    throw codedError("feed_key_mismatch", "registered feed key does not match storage");
  }
  return core;
}

function declarationFor(core, request, identity) {
  const feedKey = core.key.toString("hex");
  const unsigned = {
    created_at: request.created_at || new Date().toISOString(),
    event_id: `urn:hapa:language:feed-declaration:${feedKey}`,
    feed_id: request.feed_id,
    feed_key: feedKey,
    feed_type: request.feed_type,
    key_id: identity.keyId,
    kind: "feed_declaration",
    metadata: request.metadata || {},
    node_id: identity.nodeId,
    origin: request.origin || "hapa.language",
    privacy_class: "public_knowledge",
    public_key: identity.publicKeyBase64,
    schema_version: FEED_SCHEMA,
  };
  const digest = sha256(canonical(unsigned));
  return {
    ...unsigned,
    digest,
    signature: edSign(null, Buffer.from(digest, "ascii"), identity.privateKey).toString("base64"),
    signature_status: "signed",
  };
}

function parseBlock(rawBuffer) {
  let raw;
  try {
    raw = Buffer.isBuffer(rawBuffer) ? STRICT_UTF8.decode(rawBuffer) : String(rawBuffer);
  } catch {
    throw codedError("invalid_block", "Hypercore block is not valid UTF-8");
  }
  let value;
  let sharedCanonical;
  try {
    sharedCanonical = assertNoDuplicateJsonMembers(raw);
    value = JSON.parse(raw);
  } catch (error) {
    if (["duplicate_json_member", "invalid_unicode_scalar"].includes(error?.code)) throw error;
    throw codedError("invalid_block", "Hypercore block is not valid JSON");
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw codedError("invalid_block", "Hypercore block must be a JSON object");
  }
  return { raw, value, sharedCanonical };
}

function verifyDeclaration(raw, value, expectedFeedKey = null) {
  const errors = [];
  if (
    value.kind !== "feed_declaration" ||
    value.schema_version !== FEED_SCHEMA ||
    !ALLOWED_FEED_TYPES.has(value.feed_type)
  ) {
    errors.push("invalid_feed_declaration");
  }
  if (expectedFeedKey && value.feed_key !== expectedFeedKey) errors.push("feed_key_mismatch");
  const expectedDigest = sha256(unsignedCanonical(raw));
  if (value.digest !== expectedDigest) errors.push("declaration_digest_mismatch");
  try {
    const publicDer = Buffer.from(value.public_key || "", "base64");
    const fingerprint = sha256(publicDer);
    if (value.key_id !== `ed25519:sha256:${fingerprint}`) errors.push("declaration_key_id_mismatch");
    const publicKey = createPublicKey({ key: publicDer, type: "spki", format: "der" });
    if (
      !edVerify(
        null,
        Buffer.from(String(value.digest || ""), "ascii"),
        publicKey,
        Buffer.from(value.signature || "", "base64"),
      )
    ) {
      errors.push("declaration_signature_invalid");
    }
  } catch {
    errors.push("declaration_signature_invalid");
  }
  const violations = scanPublic(value, "declaration");
  errors.push(...violations);
  return [...new Set(errors)].sort();
}

function verifyEventBlock(raw, value, declaration = null, sharedCanonical = null) {
  const errors = verifyEventShape(value);
  const canonicalEventRaw = sharedCanonical ?? assertNoDuplicateJsonMembers(raw);
  if (raw !== canonicalEventRaw) {
    errors.push("event_not_canonical");
  }
  let expectedDigest;
  try {
    expectedDigest = sha256(unsignedCanonical(canonicalEventRaw));
  } catch {
    expectedDigest = null;
    errors.push("event_not_canonicalizable");
  }
  if (expectedDigest !== value.digest) errors.push("event_digest_mismatch");
  const payloadRaw = rawMemberValue(canonicalEventRaw, "payload");
  if (!payloadRaw || sha256(payloadRaw) !== value.payload_digest) {
    errors.push("payload_digest_mismatch");
  }
  errors.push(...scanPublic(value, "event"));
  if (declaration) {
    errors.push(...verifyFeedEventContract(value, declaration, canonicalEventRaw));
    if (value.key_id !== declaration.key_id) errors.push("event_key_id_mismatch");
    try {
      const publicKey = createPublicKey({
        key: Buffer.from(declaration.public_key, "base64"),
        type: "spki",
        format: "der",
      });
      if (
        !edVerify(
          null,
          Buffer.from(String(expectedDigest || ""), "ascii"),
          publicKey,
          Buffer.from(value.signature || "", "base64"),
        )
      ) {
        errors.push("event_signature_invalid");
      }
    } catch {
      errors.push("event_signature_invalid");
    }
  }
  return [...new Set(errors)].sort();
}

function verifyEventShape(value) {
  const errors = [];
  const keys = Object.keys(value);
  const missing = [...EVENT_FIELDS].filter((field) => !Object.hasOwn(value, field)).sort();
  const unknown = keys.filter((field) => !EVENT_FIELDS.has(field)).sort();
  if (missing.length) errors.push(`event_missing_fields:${missing.join(",")}`);
  if (unknown.length) errors.push(`event_unknown_fields:${unknown.join(",")}`);
  for (const field of [
    "event_id",
    "event_type",
    "aggregate_id",
    "aggregate_type",
    "feed_id",
    "actor_id",
    "occurred_at",
    "schema_version",
    "key_id",
    "signature",
    "signature_status",
  ]) {
    if (typeof value[field] !== "string" || !value[field]) errors.push(`event_field_invalid:${field}`);
  }
  for (const field of ["actor_pseudonym", "correlation_id", "causation_id"]) {
    if (value[field] !== null && typeof value[field] !== "string") {
      errors.push(`event_field_invalid:${field}`);
    }
  }
  if (!Number.isInteger(value.aggregate_version) || value.aggregate_version < 1) {
    errors.push("event_field_invalid:aggregate_version");
  }
  if (!Number.isInteger(value.feed_sequence) || value.feed_sequence < 0) {
    errors.push("event_field_invalid:feed_sequence");
  }
  for (const field of ["previous_digest", "payload_digest", "digest"]) {
    if (typeof value[field] !== "string" || !/^[0-9a-f]{64}$/.test(value[field])) {
      errors.push(`event_field_invalid:${field}`);
    }
  }
  if (!value.payload || typeof value.payload !== "object" || Array.isArray(value.payload)) {
    errors.push("event_field_invalid:payload");
  }
  if (!value.extensions || typeof value.extensions !== "object" || Array.isArray(value.extensions)) {
    errors.push("event_field_invalid:extensions");
  }
  if (value.schema_version !== EVENT_SCHEMA) errors.push("event_schema_unsupported");
  if (value.signature_status !== "signed_unverified") {
    errors.push("event_signature_status_invalid");
  }
  if (!["public_knowledge", "public_contribution", "aggregate_research"].includes(value.privacy_class)) {
    errors.push("private_event_denied");
  }
  if (!["public_feed", "consented_aggregate"].includes(value.export_class)) {
    errors.push("private_export_denied");
  }
  if (
    ["public_knowledge", "public_contribution"].includes(value.privacy_class) &&
    value.export_class !== "public_feed"
  ) {
    errors.push("public_export_class_mismatch");
  }
  if (value.privacy_class === "aggregate_research" && value.export_class !== "consented_aggregate") {
    errors.push("aggregate_export_class_mismatch");
  }
  if (value.privacy_class === "aggregate_research") {
    const consent = value.payload?.consent;
    if (!consent || typeof consent !== "object" || Array.isArray(consent) || consent.allowed !== true) {
      errors.push("aggregate_consent_required");
    }
    if (!consent || typeof consent !== "object" || Array.isArray(consent) || consent.cohort_safe !== true) {
      errors.push("aggregate_cohort_safety_required");
    }
  }
  return errors;
}

function lineageObject(value) {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function lineageUnicodeLength(value) {
  return Array.from(value).length;
}

function lineagePublicLabel(value, maximum) {
  return (
    typeof value === "string" &&
    lineageUnicodeLength(value) > 0 &&
    lineageUnicodeLength(value) <= maximum &&
    LINEAGE_PUBLIC_IDENTIFIER.test(value)
  );
}

function lineageOpaqueIdentifier(value, maximum) {
  return (
    typeof value === "string" &&
    lineageUnicodeLength(value) > 0 &&
    lineageUnicodeLength(value) <= maximum &&
    LINEAGE_OPAQUE_IDENTIFIER.test(value)
  );
}

function lineagePrefixedIdentifier(value, prefix, maximum) {
  return (
    lineageOpaqueIdentifier(value, maximum) &&
    value.startsWith(prefix) &&
    lineageOpaqueIdentifier(value.slice(prefix.length), maximum - lineageUnicodeLength(prefix))
  );
}

function verifyLineageExactKeys(value, fields, label, errors) {
  if (!lineageObject(value)) {
    errors.push(`${label}_object_required`);
    return false;
  }
  const expected = new Set(fields);
  const missing = fields.filter((field) => !Object.hasOwn(value, field)).sort();
  const unknown = Object.keys(value).filter((field) => !expected.has(field)).sort();
  if (missing.length) errors.push(`${label}_missing_fields:${missing.join(",")}`);
  if (unknown.length) errors.push(`${label}_unknown_fields:${unknown.join(",")}`);
  return missing.length === 0 && unknown.length === 0;
}

function verifyLineageStringList(value, label, errors) {
  if (!Array.isArray(value)) {
    errors.push(`${label}_array_required`);
    return false;
  }
  if (value.some((item) => typeof item !== "string" || !item)) {
    errors.push(`${label}_string_items_required`);
    return false;
  }
  if (new Set(value).size !== value.length) errors.push(`${label}_duplicate_items`);
  return true;
}

function verifyLineageArtifactRef(value, label, errors) {
  const exact = verifyLineageExactKeys(
    value,
    ["artifact_kind", "artifact_id", "version", "digest"],
    label,
    errors,
  );
  if (!exact) return false;
  let valid = true;
  if (typeof value.artifact_kind !== "string" || !/^[a-z][a-z0-9_]{1,63}$/.test(value.artifact_kind)) {
    errors.push(`${label}_artifact_kind_invalid`);
    valid = false;
  }
  if (
    !lineageOpaqueIdentifier(value.artifact_id, 1024)
  ) {
    errors.push(`${label}_artifact_id_invalid`);
    valid = false;
  }
  const semver = /^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/;
  if (value.version === null) {
    if (value.artifact_kind !== "media") {
      errors.push(`${label}_null_version_non_media`);
      valid = false;
    }
  } else if (typeof value.version !== "string" || !semver.test(value.version)) {
    errors.push(`${label}_version_invalid`);
    valid = false;
  }
  if (typeof value.digest !== "string" || !/^[0-9a-f]{64}$/.test(value.digest)) {
    errors.push(`${label}_digest_invalid`);
    valid = false;
  }
  return valid;
}

function verifyLineageRefList(value, label, errors) {
  if (!Array.isArray(value)) {
    errors.push(`${label}_array_required`);
    return false;
  }
  let valid = true;
  for (let index = 0; index < value.length; index += 1) {
    valid = verifyLineageArtifactRef(value[index], `${label}[${index}]`, errors) && valid;
  }
  if (valid) {
    const keys = value.map((item) => canonical(item));
    if (new Set(keys).size !== keys.length) errors.push(`${label}_duplicate_refs`);
    const sorted = [...keys].sort(compareUnicodeCodePoints);
    if (keys.some((key, index) => key !== sorted[index])) errors.push(`${label}_not_sorted`);
  }
  return valid;
}

function parseLineageSemver(value) {
  if (typeof value !== "string") return null;
  const matched = value.match(
    /^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/,
  );
  if (!matched) return null;
  return {
    core: matched.slice(1, 4).map((item) => BigInt(item)),
    prerelease: matched[4] === undefined ? null : matched[4].split("."),
  };
}

function compareLineageSemver(left, right) {
  const a = parseLineageSemver(left);
  const b = parseLineageSemver(right);
  if (!a || !b) return null;
  for (let index = 0; index < 3; index += 1) {
    if (a.core[index] !== b.core[index]) return a.core[index] < b.core[index] ? -1 : 1;
  }
  if (a.prerelease === null || b.prerelease === null) {
    if (a.prerelease === b.prerelease) return 0;
    return a.prerelease === null ? 1 : -1;
  }
  const length = Math.max(a.prerelease.length, b.prerelease.length);
  for (let index = 0; index < length; index += 1) {
    if (a.prerelease[index] === undefined) return -1;
    if (b.prerelease[index] === undefined) return 1;
    const aNumeric = /^[0-9]+$/.test(a.prerelease[index]);
    const bNumeric = /^[0-9]+$/.test(b.prerelease[index]);
    if (aNumeric && bNumeric) {
      const aNumber = BigInt(a.prerelease[index]);
      const bNumber = BigInt(b.prerelease[index]);
      if (aNumber !== bNumber) return aNumber < bNumber ? -1 : 1;
    } else if (aNumeric !== bNumeric) {
      return aNumeric ? -1 : 1;
    } else {
      const difference = compareUnicodeCodePoints(a.prerelease[index], b.prerelease[index]);
      if (difference) return difference;
    }
  }
  return 0;
}

function lineageUtcKey(value) {
  if (typeof value !== "string") return null;
  const matched = value.match(
    /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?Z$/,
  );
  if (!matched || Number(matched[1]) < 1) return null;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return null;
  const components = matched.slice(1, 7).map(Number);
  if (
    parsed.getUTCFullYear() !== components[0] ||
    parsed.getUTCMonth() + 1 !== components[1] ||
    parsed.getUTCDate() !== components[2] ||
    parsed.getUTCHours() !== components[3] ||
    parsed.getUTCMinutes() !== components[4] ||
    parsed.getUTCSeconds() !== components[5]
  ) {
    return null;
  }
  return `${matched.slice(1, 7).join("")}.${(matched[7] || "").padEnd(6, "0")}`;
}

function verifyLineageScope(value, errors) {
  if (value === null) return true;
  const listFields = [
    "languages",
    "regions",
    "communities",
    "age_groups",
    "registers",
    "interaction_contexts",
    "media",
  ];
  if (!verifyLineageExactKeys(value, [...listFields, "time"], "lineage_scope", errors)) {
    return false;
  }
  for (const field of listFields) {
    if (verifyLineageStringList(value[field], `lineage_scope_${field}`, errors)) {
      if (
        value[field].some(
          (item) => !lineagePublicLabel(item, 256),
        )
      ) {
        errors.push(`lineage_scope_${field}_identifier_invalid`);
      }
    }
  }
  if (verifyLineageExactKeys(value.time, ["start", "end"], "lineage_scope_time", errors)) {
    const keys = {};
    for (const field of ["start", "end"]) {
      keys[field] = value.time[field] === null ? null : lineageUtcKey(value.time[field]);
      if (value.time[field] !== null && keys[field] === null) {
        errors.push(`lineage_scope_time_${field}_invalid`);
      }
    }
    if (keys.start !== null && keys.end !== null && keys.start > keys.end) {
      errors.push("lineage_scope_time_order_invalid");
    }
  }
  return true;
}

function verifyLineagePresentation(value, errors) {
  if (value === null) return true;
  if (!lineageObject(value)) {
    errors.push("lineage_presentation_object_required");
    return false;
  }
  const allowed = new Set(["card_form", "density", "collapsed_sections", "media_visibility"]);
  const unknown = Object.keys(value).filter((field) => !allowed.has(field)).sort();
  if (!Object.keys(value).length) errors.push("lineage_presentation_empty");
  if (unknown.length) errors.push(`lineage_presentation_unknown_fields:${unknown.join(",")}`);
  if (
    Object.hasOwn(value, "card_form") &&
    !["chip", "mini", "standard", "detail", "hero"].includes(value.card_form)
  ) {
    errors.push("lineage_presentation_card_form_invalid");
  }
  if (
    Object.hasOwn(value, "density") &&
    !["compact", "comfortable", "expanded"].includes(value.density)
  ) {
    errors.push("lineage_presentation_density_invalid");
  }
  if (Object.hasOwn(value, "collapsed_sections")) {
    const validSections = verifyLineageStringList(
      value.collapsed_sections,
      "lineage_presentation_collapsed_sections",
      errors,
    );
    if (
      validSections &&
      value.collapsed_sections.some(
        (item) => !lineageOpaqueIdentifier(item, 128),
      )
    ) {
      errors.push("lineage_presentation_collapsed_sections_identifier_invalid");
    }
  }
  if (
    Object.hasOwn(value, "media_visibility") &&
    !["auto", "visible", "hidden"].includes(value.media_visibility)
  ) {
    errors.push("lineage_presentation_media_visibility_invalid");
  }
  return unknown.length === 0;
}

function verifyLineageAction(action, actionRaw, event, errors) {
  const fields = [
    "schema_version",
    "action_id",
    "action",
    "strategy",
    "occurred_at",
    "actor_ref",
    "card_id",
    "card_version",
    "inputs",
    "result",
    "expected_heads",
    "scope",
    "evidence_refs",
    "governance_ref",
    "presentation",
    "withdrawal",
    "compensates_action_id",
    "publication",
    "request_digest",
    "inverse",
    "extensions",
  ];
  if (!verifyLineageExactKeys(action, fields, "lineage_action", errors)) return;
  const actionNames = new Set([
    "fork",
    "cite",
    "merge",
    "supersede",
    "retract",
    "withdraw",
    "compensate",
  ]);
  if (action.schema_version !== "hapa.language.artifact-lineage-action.v1") {
    errors.push("lineage_action_schema_mismatch");
  }
  if (
    !lineagePrefixedIdentifier(
      action.action_id,
      "urn:hapa:language:lineage-action:",
      512,
    )
  ) {
    errors.push("lineage_action_id_invalid");
  }
  if (!actionNames.has(action.action)) errors.push("lineage_action_name_invalid");
  if (
    lineageUtcKey(action.occurred_at) === null
  ) {
    errors.push("lineage_action_timestamp_invalid");
  }
  if (
    !verifyLineageExactKeys(action.actor_ref, ["actor_id", "key_id"], "lineage_actor_ref", errors) ||
    !lineageOpaqueIdentifier(action.actor_ref.actor_id, 512) ||
    typeof action.actor_ref.key_id !== "string" ||
    !/^[A-Za-z0-9][A-Za-z0-9:._-]{0,255}$/.test(action.actor_ref.key_id)
  ) {
    errors.push("lineage_actor_ref_invalid");
  }
  if (
    !lineageOpaqueIdentifier(action.card_id, 1024)
  ) {
    errors.push("lineage_card_id_invalid");
  }
  if (parseLineageSemver(action.card_version) === null) errors.push("lineage_card_version_invalid");

  const inputsValid = verifyLineageRefList(action.inputs, "lineage_inputs", errors);
  const headsValid = verifyLineageRefList(action.expected_heads, "lineage_expected_heads", errors);
  verifyLineageRefList(action.evidence_refs, "lineage_evidence_refs", errors);
  const inputs = Array.isArray(action.inputs) ? action.inputs : [];
  const expectedHeads = Array.isArray(action.expected_heads) ? action.expected_heads : [];
  let resultValid = action.result === null;
  if (action.result !== null) {
    resultValid = verifyLineageArtifactRef(action.result, "lineage_result", errors);
  }
  if (action.governance_ref !== null) {
    verifyLineageArtifactRef(action.governance_ref, "lineage_governance_ref", errors);
  }
  verifyLineageScope(action.scope, errors);
  verifyLineagePresentation(action.presentation, errors);

  if (!verifyLineageExactKeys(action.publication, ["privacy_class", "export_class", "payload_policy", "acknowledgement_state"], "lineage_publication", errors)) {
    errors.push("lineage_publication_invalid");
  } else if (
    !["public_knowledge", "public_contribution"].includes(action.publication.privacy_class) ||
    action.publication.export_class !== "public_feed" ||
    action.publication.payload_policy !== "receipt_only" ||
    action.publication.acknowledgement_state !== "pending"
  ) {
    errors.push("lineage_publication_invalid");
  }

  if (!lineageObject(action.extensions) || Object.keys(action.extensions).length) {
    errors.push("lineage_extensions_must_be_empty");
  }

  const terminal = action.action === "retract" || action.action === "withdraw";
  const mutation = new Set(["fork", "merge", "supersede", "retract", "withdraw"]);
  if (action.action === "fork" && (inputs.length !== 1 || action.result === null)) {
    errors.push("lineage_fork_shape_invalid");
  }
  if (action.action === "cite" && (!inputs.length || action.result !== null)) {
    errors.push("lineage_cite_shape_invalid");
  }
  if (action.action === "merge") {
    if (!["explicit_synthesis", "presentation_mvr"].includes(action.strategy) || inputs.length < 2) {
      errors.push("lineage_merge_shape_invalid");
    }
    if (action.strategy === "explicit_synthesis" && action.result === null) {
      errors.push("lineage_explicit_synthesis_result_required");
    }
    if (action.strategy === "presentation_mvr" && (action.result !== null || action.presentation === null)) {
      errors.push("lineage_presentation_mvr_shape_invalid");
    }
  } else if (action.strategy !== null) {
    errors.push("lineage_strategy_reserved");
  }
  if (
    action.action === "supersede" &&
    (!inputs.length || action.result === null || action.scope === null)
  ) {
    errors.push("lineage_supersede_shape_invalid");
  }
  if (terminal && (inputs.length !== 1 || action.result !== null)) {
    errors.push("lineage_terminal_shape_invalid");
  }
  if (
    action.action === "compensate" &&
    (inputs.length ||
      action.result !== null ||
      !lineagePrefixedIdentifier(
        action.compensates_action_id,
        "urn:hapa:language:lineage-action:",
        512,
      ))
  ) {
    errors.push("lineage_compensation_shape_invalid");
  }
  if (action.action !== "compensate" && action.compensates_action_id !== null) {
    errors.push("lineage_compensation_reserved");
  }
  if (!(action.action === "merge" && action.strategy === "presentation_mvr") && action.presentation !== null) {
    errors.push("lineage_presentation_reserved");
  }

  if (action.action === "withdraw") {
    if (
      !verifyLineageExactKeys(
        action.withdrawal,
        ["reason_code", "protected_payload_retained", "media_access", "replicated_bytes"],
        "lineage_withdrawal",
        errors,
      ) ||
      typeof action.withdrawal.reason_code !== "string" ||
      !/^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$/.test(action.withdrawal.reason_code) ||
      action.withdrawal.reason_code.length > 128 ||
      action.withdrawal.protected_payload_retained !== false ||
      action.withdrawal.media_access !== "withdraw_where_possible" ||
      action.withdrawal.replicated_bytes !== "may_remain" ||
      !lineageObject(action.extensions) ||
      Object.keys(action.extensions).length
    ) {
      errors.push("lineage_withdrawal_invalid");
    }
  } else if (action.withdrawal !== null) {
    errors.push("lineage_withdrawal_reserved");
  }

  if (terminal || action.action === "compensate") {
    if (action.inverse !== null) errors.push("lineage_inverse_terminal_denied");
  } else if (
    !verifyLineageExactKeys(action.inverse, ["action", "compensates_action_id", "available"], "lineage_inverse", errors) ||
    action.inverse.action !== "compensate" ||
    action.inverse.compensates_action_id !== action.action_id ||
    action.inverse.available !== true
  ) {
    errors.push("lineage_inverse_invalid");
  }

  if (inputsValid && headsValid) {
    const inputsCanonical = canonical(inputs);
    const headsCanonical = canonical(expectedHeads);
    if (mutation.has(action.action)) {
      if (inputsCanonical !== headsCanonical) errors.push("lineage_expected_heads_mismatch");
    } else if (expectedHeads.length) {
      errors.push("lineage_expected_heads_reserved");
    }
    if (resultValid && action.result !== null) {
      const resultKey = canonical(action.result);
      if (inputs.some((item) => canonical(item) === resultKey)) {
        errors.push("lineage_result_self_reference");
      }
      if (["fork", "merge", "supersede"].includes(action.action)) {
        if (action.result.artifact_kind === "media" || action.result.version === null) {
          errors.push("lineage_result_immutable_media");
        }
        if (inputs.some((item) => item.artifact_kind !== action.result.artifact_kind)) {
          errors.push("lineage_result_kind_mismatch");
        }
        const sameIdentity = inputs.filter(
          (item) => item.artifact_id === action.result.artifact_id,
        );
        if (action.action === "supersede" && sameIdentity.length !== inputs.length) {
          errors.push("lineage_supersede_identity_mismatch");
        }
        if (
          sameIdentity.some(
            (item) => compareLineageSemver(action.result.version, item.version) <= 0,
          )
        ) {
          errors.push("lineage_result_version_not_advanced");
        }
      }
    }
  }

  if (typeof action.request_digest !== "string" || !/^[0-9a-f]{64}$/.test(action.request_digest)) {
    errors.push("lineage_request_digest_invalid");
  } else {
    try {
      if (sha256(canonicalWithoutMembers(actionRaw, ["request_digest"])) !== action.request_digest) {
        errors.push("lineage_request_digest_mismatch");
      }
    } catch {
      errors.push("lineage_request_digest_mismatch");
    }
  }

  if (
    event.actor_id !== action.actor_ref?.actor_id ||
    event.aggregate_id !== action.card_id ||
    event.privacy_class !== action.publication?.privacy_class ||
    event.export_class !== action.publication?.export_class ||
    event.occurred_at !== action.occurred_at
  ) {
    errors.push("lineage_event_action_envelope_mismatch");
  }
}

function verifyLineagePayload(event, canonicalEventRaw) {
  const errors = [];
  if (!lineageOpaqueIdentifier(event.feed_id, 512)) {
    errors.push("lineage_feed_id_invalid");
  }
  const receipt = event.payload;
  const receiptFields = [
    "schema_version",
    "kind",
    "receipt_id",
    "origin_key",
    "action",
    "tombstone",
    "receipt_digest",
  ];
  if (!verifyLineageExactKeys(receipt, receiptFields, "lineage_receipt", errors)) return errors;
  const payloadRaw = rawMemberValue(canonicalEventRaw, "payload");
  const actionRaw = payloadRaw ? rawMemberValue(payloadRaw, "action") : null;
  if (!payloadRaw || !actionRaw) {
    errors.push("lineage_receipt_raw_contract_invalid");
    return errors;
  }
  if (receipt.schema_version !== "hapa.language.artifact-lineage.v1") {
    errors.push("lineage_receipt_schema_mismatch");
  }
  if (receipt.kind !== "artifact_lineage") errors.push("lineage_receipt_kind_mismatch");
  verifyLineageAction(receipt.action, actionRaw, event, errors);

  if (
    typeof receipt.origin_key !== "string" ||
    !/^[A-Za-z0-9][A-Za-z0-9:._-]{0,255}$/.test(receipt.origin_key) ||
    receipt.origin_key !== receipt.action?.actor_ref?.key_id ||
    receipt.origin_key !== event.key_id
  ) {
    errors.push("lineage_origin_key_mismatch");
  }
  const expectedReceiptId = `urn:hapa:language:lineage-receipt:${receipt.action?.request_digest || ""}`;
  if (receipt.receipt_id !== expectedReceiptId) errors.push("lineage_receipt_id_mismatch");
  const expectedEventId = `urn:hapa:language:event:artifact-lineage:${receipt.receipt_digest || ""}`;
  if (event.event_id !== expectedEventId) errors.push("lineage_event_id_mismatch");

  const terminal = receipt.action?.action === "retract" || receipt.action?.action === "withdraw";
  if (terminal) {
    if (
      !verifyLineageExactKeys(
        receipt.tombstone,
        ["state", "target", "protected_payload_retained"],
        "lineage_tombstone",
        errors,
      )
    ) {
      errors.push("lineage_tombstone_invalid");
    } else {
      verifyLineageArtifactRef(receipt.tombstone.target, "lineage_tombstone_target", errors);
      const expectedState = receipt.action.action === "retract" ? "retracted" : "withdrawn";
      const terminalInputs = Array.isArray(receipt.action.inputs) ? receipt.action.inputs : [];
      if (
        receipt.tombstone.state !== expectedState ||
        receipt.tombstone.protected_payload_retained !== false ||
        terminalInputs.length !== 1 ||
        canonical(receipt.tombstone.target) !== canonical(terminalInputs[0])
      ) {
        errors.push("lineage_tombstone_invalid");
      }
    }
  } else if (receipt.tombstone !== null) {
    errors.push("lineage_tombstone_reserved");
  }

  if (typeof receipt.receipt_digest !== "string" || !/^[0-9a-f]{64}$/.test(receipt.receipt_digest)) {
    errors.push("lineage_receipt_digest_invalid");
  } else {
    try {
      if (sha256(canonicalWithoutMembers(payloadRaw, ["receipt_digest"])) !== receipt.receipt_digest) {
        errors.push("lineage_receipt_digest_mismatch");
      }
    } catch {
      errors.push("lineage_receipt_digest_mismatch");
    }
  }
  if (event.aggregate_version !== 1) errors.push("lineage_aggregate_version_mismatch");
  if (lineageObject(event.extensions) && Object.keys(event.extensions).length) {
    errors.push("lineage_event_extensions_denied");
  }
  for (const field of ["actor_pseudonym", "correlation_id", "causation_id"]) {
    if (event[field] !== null) errors.push(`lineage_event_metadata_denied:${field}`);
  }
  return errors;
}

function verifyFeedEventContract(value, declaration, canonicalEventRaw) {
  const contract = FEED_EVENT_CONTRACTS[declaration.feed_type];
  if (!contract) return ["feed_event_contract_unknown"];
  const errors = [];
  if (value.event_type !== contract.eventType) errors.push("feed_event_type_mismatch");
  if (value.aggregate_type !== contract.aggregateType) errors.push("feed_aggregate_type_mismatch");
  if (value.payload?.kind !== contract.payloadKind) errors.push("feed_payload_kind_mismatch");
  if (value.payload?.schema_version !== contract.payloadSchema) {
    errors.push("feed_payload_schema_mismatch");
  }
  if (declaration.feed_type === "lineage") {
    errors.push(...verifyLineagePayload(value, canonicalEventRaw));
  }
  return errors;
}

function verifyEventPosition(value, declaration, blockIndex, previousValue = null) {
  const errors = [];
  if (value.feed_id !== declaration.feed_id) errors.push("event_feed_id_mismatch");
  if (value.feed_sequence !== blockIndex - 1) errors.push("event_feed_sequence_mismatch");
  if (blockIndex === 1) {
    if (value.previous_digest !== GENESIS_DIGEST) errors.push("event_genesis_parent_mismatch");
  } else if (previousValue && value.previous_digest !== previousValue.digest) {
    errors.push("event_previous_digest_mismatch");
  }
  return errors;
}

async function verifyAncestryThrough(core, declaration, blockIndex) {
  const missing = [];
  let previousValue = null;
  let target = null;
  for (let index = 1; index <= blockIndex; index += 1) {
    if (!(await core.has(index))) {
      missing.push(index);
      continue;
    }
    // A descendant is retained as a sparse, unverified block until every prior
    // application block is locally present.  Hypercore proof validity alone is
    // not Hapa event ancestry validity.
    if (missing.length) continue;
    const parsed = parseBlock(await core.get(index, { wait: false }));
    const errors = [
      ...verifyEventBlock(parsed.raw, parsed.value, declaration, parsed.sharedCanonical),
      ...verifyEventPosition(parsed.value, declaration, index, previousValue),
    ];
    if (errors.length) {
      return {
        verified: false,
        missing,
        invalid: { block_index: index, event_id: parsed.value.event_id, errors },
        target: null,
      };
    }
    previousValue = parsed.value;
    if (index === blockIndex) target = parsed;
  }
  return { verified: missing.length === 0, missing, invalid: null, target };
}

function rawEventFromRequest(request) {
  let raw;
  if (typeof request.event_canonical === "string") raw = request.event_canonical;
  else if (request.event && typeof request.event === "object") raw = canonical(request.event);
  else if (request.block && typeof request.block === "object") raw = canonical(request.block);
  else throw codedError("event_required", "event or event_canonical is required");
  const parsed = parseBlock(Buffer.from(raw));
  return parsed;
}

async function doctor() {
  const nodeMajor = Number.parseInt(process.versions.node.split(".")[0], 10);
  const versionsOk = HYPERCORE_VERSION === "11.33.2" && HYPERSWARM_VERSION === "4.17.0";
  const runtimeOk = Number.isInteger(nodeMajor) && nodeMajor >= 20;
  const importOk = typeof Hypercore === "function" && typeof Hyperswarm === "function";
  return {
    ok: true,
    command: "doctor",
    protocol: PROTOCOL,
    available: runtimeOk && versionsOk && importOk,
    status: runtimeOk && versionsOk && importOk ? "available" : "degraded",
    reason: runtimeOk && versionsOk && importOk ? null : "runtime_or_dependency_mismatch",
    node: { version: process.versions.node, supported: runtimeOk },
    dependencies: {
      hypercore: { version: HYPERCORE_VERSION, expected: "11.33.2", available: typeof Hypercore === "function" },
      hyperswarm: { version: HYPERSWARM_VERSION, expected: "4.17.0", available: typeof Hyperswarm === "function" },
    },
    features: {
      actual_hypercore: true,
      sparse_blocks: true,
      catalog_and_bundle_cores: true,
      loopback_serve: true,
      autobase: false,
      hyperbee: false,
    },
  };
}

async function feedInit(paths, request) {
  if (typeof request.feed_id !== "string" || !request.feed_id.trim()) {
    throw codedError("invalid_feed_id", "feed_id is required");
  }
  const feedType = request.feed_type || request.kind;
  if (!ALLOWED_FEED_TYPES.has(feedType)) {
    throw codedError("invalid_feed_type", "feed_type must be catalog, bundle, media, or lineage");
  }
  if (feedType === "lineage" && !lineageOpaqueIdentifier(request.feed_id, 512)) {
    throw codedError("invalid_feed_id", "lineage feed_id must be a bounded opaque identifier");
  }
  request = { ...request, feed_type: feedType };
  const violations = scanPublic(request.metadata || {}, "metadata");
  if (violations.length) throw codedError("privacy_denied", "feed metadata contains private fields", violations);
  mkdirSafe(paths, paths.originRoot);
  const registry = loadRegistry(paths);
  const existing = registry.feeds.find((record) => record.role === "origin" && record.feed_id === request.feed_id);
  if (existing) {
    if (existing.feed_type !== feedType) throw codedError("feed_conflict", "feed_id already has another type");
    const core = await openRecord(paths, existing);
    try {
      return {
        ok: true,
        command: "feed.init",
        status: "ready",
        idempotent: true,
        feed_id: existing.feed_id,
        feed_type: existing.feed_type,
        feed_key: existing.feed_key,
        feed_length: core.length,
        declaration: parseBlock(await core.get(0, { wait: false })).value,
      };
    } finally {
      await core.close();
    }
  }
  const storage = resolve(paths.originRoot, sha256(request.feed_id));
  assertContainedPath(paths, storage, { auditTree: true });
  const core = new Hypercore(storage);
  await core.ready();
  try {
    if (core.length > 0) {
      const recovered = parseBlock(await core.get(0, { wait: false }));
      const recoveryErrors = verifyDeclaration(recovered.raw, recovered.value, core.key.toString("hex"));
      if (
        recovered.value.feed_id !== request.feed_id ||
        recovered.value.feed_type !== feedType
      ) {
        recoveryErrors.push("recovered_declaration_identity_mismatch");
      }
      if (recoveryErrors.length) {
        throw codedError("feed_recovery_required", "existing feed declaration is invalid", recoveryErrors);
      }
      const record = {
        role: "origin",
        feed_id: request.feed_id,
        feed_type: feedType,
        feed_key: core.key.toString("hex"),
        storage: safeRelative(paths, storage),
        created_at: recovered.value.created_at,
      };
      registry.feeds.push(record);
      saveRegistry(paths, registry);
      return {
        ok: true,
        command: "feed.init",
        status: "ready",
        idempotent: true,
        recovered: true,
        feed_id: record.feed_id,
        feed_type: record.feed_type,
        feed_key: record.feed_key,
        feed_length: core.length,
        declaration: recovered.value,
      };
    }
    const identity = ensureIdentity(paths);
    const declaration = declarationFor(core, request, identity);
    const raw = canonical(declaration);
    const declarationErrors = verifyDeclaration(raw, declaration, core.key.toString("hex"));
    if (declarationErrors.length) throw codedError("invalid_declaration", "generated declaration failed", declarationErrors);
    await core.append(Buffer.from(raw, "utf8"));
    const record = {
      role: "origin",
      feed_id: request.feed_id,
      feed_type: feedType,
      feed_key: core.key.toString("hex"),
      storage: safeRelative(paths, storage),
      created_at: declaration.created_at,
    };
    registry.feeds.push(record);
    saveRegistry(paths, registry);
    return {
      ok: true,
      command: "feed.init",
      status: "ready",
      idempotent: false,
      feed_id: record.feed_id,
      feed_type: record.feed_type,
      feed_key: record.feed_key,
      feed_length: core.length,
      declaration,
    };
  } finally {
    await core.close();
  }
}

async function feedAppend(paths, request) {
  const registry = loadRegistry(paths);
  const record = findRecord(registry, request, { role: "origin" });
  const core = await openRecord(paths, record);
  try {
    if (!core.writable) throw codedError("feed_read_only", "origin feed is not writable");
    const declarationBlock = parseBlock(await core.get(0, { wait: false }));
    const declarationErrors = verifyDeclaration(declarationBlock.raw, declarationBlock.value, record.feed_key);
    if (declarationErrors.length) throw codedError("invalid_declaration", "feed declaration is invalid", declarationErrors);
    const parsed = rawEventFromRequest(request);
    const errors = verifyEventBlock(
      parsed.raw,
      parsed.value,
      declarationBlock.value,
      parsed.sharedCanonical,
    );
    if (errors.length) throw codedError("invalid_event", "event failed publication verification", errors);
    for (let index = 1; index < core.length; index += 1) {
      const current = parseBlock(await core.get(index, { wait: false })).value;
      if (current.event_id !== parsed.value.event_id) continue;
      if (current.digest !== parsed.value.digest) {
        throw codedError("event_identity_conflict", "event_id already has a different digest");
      }
      return {
        ok: true,
        command: "feed.append",
        status: "acknowledged",
        idempotent: true,
        receipt: {
          feed_key: record.feed_key,
          block_index: index,
          feed_length: index + 1,
          event_id: parsed.value.event_id,
          digest: parsed.value.digest,
        },
      };
    }
    const blockIndex = core.length;
    const previousValue =
      blockIndex === 1 ? null : parseBlock(await core.get(blockIndex - 1, { wait: false })).value;
    const positionErrors = verifyEventPosition(
      parsed.value,
      declarationBlock.value,
      blockIndex,
      previousValue,
    );
    if (positionErrors.length) {
      throw codedError("invalid_event_chain", "event does not extend the origin feed", positionErrors);
    }
    await core.append(Buffer.from(parsed.raw, "utf8"));
    return {
      ok: true,
      command: "feed.append",
      status: "acknowledged",
      idempotent: false,
      receipt: {
        feed_key: record.feed_key,
        block_index: blockIndex,
        feed_length: core.length,
        event_id: parsed.value.event_id,
        digest: parsed.value.digest,
      },
    };
  } finally {
    await core.close();
  }
}

function blockRequestSet(request, length) {
  let requested = request.blocks;
  if (requested === undefined || requested === null) requested = [];
  if (requested === "all") return Array.from({ length }, (_, index) => index);
  if (typeof requested === "string") {
    requested = requested.split(",").filter(Boolean).map((value) => Number.parseInt(value, 10));
  }
  if (!Array.isArray(requested)) throw codedError("invalid_blocks", "blocks must be an array, comma list, or all");
  const indexes = requested.map((item) => (typeof item === "object" && item !== null ? item.index : item));
  for (const index of indexes) {
    if (!Number.isInteger(index) || index < 0 || index >= length) {
      throw codedError("invalid_block_index", "requested block is outside the feed");
    }
  }
  return [...new Set(indexes)].sort((a, b) => a - b);
}

async function feedInspect(paths, request) {
  const registry = loadRegistry(paths);
  const record = findRecord(registry, request);
  const core = await openRecord(paths, record);
  try {
    const available = [];
    for (let index = 0; index < core.length; index += 1) {
      if (await core.has(index)) available.push(index);
    }
    let requested;
    if (request.blocks === undefined) requested = available;
    else requested = blockRequestSet(request, core.length);
    const blocks = [];
    if (request.include_blocks !== false) {
      for (const index of requested) {
        if (!(await core.has(index))) continue;
        const parsed = parseBlock(await core.get(index, { wait: false }));
        // Embed the authenticated block bytes directly in the JSON response so
        // integers above Number.MAX_SAFE_INTEGER are not rounded by inspection.
        blocks.push({ index, value: rawJsonValue(parsed.raw) });
      }
    }
    return {
      ok: true,
      command: "feed.inspect",
      status: available.length === core.length ? "complete" : "partial",
      feed_id: record.feed_id,
      feed_type: record.feed_type,
      feed_key: record.feed_key,
      role: record.role,
      feed_length: core.length,
      contiguous_length: core.contiguousLength,
      available_blocks: available,
      missing_blocks: Array.from({ length: core.length }, (_, index) => index).filter((index) => !available.includes(index)),
      blocks,
    };
  } finally {
    await core.close();
  }
}

async function feedVerify(paths, request) {
  const registry = loadRegistry(paths);
  const record = findRecord(registry, request);
  const core = await openRecord(paths, record);
  try {
    const errors = [];
    const missingBlocks = [];
    const unverifiedBlocks = [];
    let declaration = null;
    let ancestryAvailable = true;
    if (!(await core.has(0))) {
      missingBlocks.push(0);
      ancestryAvailable = false;
    } else {
      const parsed = parseBlock(await core.get(0, { wait: false }));
      declaration = parsed.value;
      const blockErrors = verifyDeclaration(parsed.raw, parsed.value, record.feed_key);
      if (blockErrors.length) {
        errors.push({ block_index: 0, errors: blockErrors });
        ancestryAvailable = false;
      }
    }
    const verifiedBlocks = declaration && ancestryAvailable ? [0] : [];
    let previousValue = null;
    for (let index = 1; index < core.length; index += 1) {
      if (!(await core.has(index))) {
        missingBlocks.push(index);
        ancestryAvailable = false;
        continue;
      }
      if (!ancestryAvailable) {
        unverifiedBlocks.push(index);
        continue;
      }
      const parsed = parseBlock(await core.get(index, { wait: false }));
      const blockErrors = [
        ...verifyEventBlock(
          parsed.raw,
          parsed.value,
          declaration,
          parsed.sharedCanonical,
        ),
        ...verifyEventPosition(parsed.value, declaration, index, previousValue),
      ];
      if (blockErrors.length) {
        errors.push({ block_index: index, event_id: parsed.value.event_id, errors: blockErrors });
        ancestryAvailable = false;
      } else {
        verifiedBlocks.push(index);
        previousValue = parsed.value;
      }
    }
    return {
      ok: errors.length === 0,
      command: "feed.verify",
      status: errors.length ? "quarantined" : missingBlocks.length || unverifiedBlocks.length ? "partial" : "verified",
      feed_id: record.feed_id,
      feed_key: record.feed_key,
      feed_length: core.length,
      verified_blocks: verifiedBlocks,
      missing_blocks: missingBlocks,
      unverified_blocks: unverifiedBlocks,
      errors,
    };
  } finally {
    await core.close();
  }
}

function waitForListening(server) {
  return new Promise((accept, reject) => {
    server.once("listening", accept);
    server.once("error", reject);
  });
}

function waitForConnect(socket) {
  return new Promise((accept, reject) => {
    if (socket.readyState === "open") return accept();
    socket.once("connect", accept);
    socket.once("error", reject);
  });
}

function withTimeout(promise, milliseconds, code = "peer_timeout") {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(codedError(code, "peer operation timed out")), milliseconds);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

async function serve(paths, request, emit) {
  const host = request.host || "127.0.0.1";
  if (!["127.0.0.1", "::1"].includes(host)) {
    throw codedError("loopback_required", "serve binds only to a literal loopback address");
  }
  const port = request.port === undefined ? 0 : Number(request.port);
  if (!Number.isInteger(port) || port < 0 || port > 65535) throw codedError("invalid_port", "port is invalid");
  const registry = loadRegistry(paths);
  const records = registry.feeds.filter((record) => record.role === "origin");
  if (!records.length) throw codedError("no_origin_feeds", "initialize at least one origin feed before serving");
  const cores = [];
  for (const record of records) cores.push(await openRecord(paths, record));
  const active = new Set();
  const server = net.createServer((socket) => {
    active.add(socket);
    socket.once("close", () => active.delete(socket));
    socket.on("error", () => {});
    let protocol = cores[0].replicate(false);
    for (let index = 1; index < cores.length; index += 1) cores[index].replicate(protocol);
    protocol.on("error", () => socket.destroy());
    socket.pipe(protocol).pipe(socket);
  });
  server.listen({ host, port });
  await waitForListening(server);
  const address = server.address();
  emit({
    ok: true,
    command: "serve",
    status: "serving",
    protocol: PROTOCOL,
    transport: "loopback-hypercore-noise",
    host,
    port: typeof address === "object" && address ? address.port : port,
    feed_keys: records.map((record) => record.feed_key).sort(),
    pid: process.pid,
  });
  await new Promise((accept) => {
    let closing = false;
    const close = () => {
      if (closing) return;
      closing = true;
      for (const socket of active) socket.destroy();
      server.close(() => accept());
    };
    process.once("SIGTERM", close);
    process.once("SIGINT", close);
  });
  await Promise.all(cores.map((core) => core.close()));
  return null;
}

function normalizeSelections(request) {
  let selections = request.selections || request.feeds;
  if (!selections && request.feed_key) selections = [request];
  if (!Array.isArray(selections) || !selections.length) {
    throw codedError("selection_required", "at least one feed selection is required");
  }
  const seen = new Set();
  return selections.map((raw) => {
    if (!raw || typeof raw !== "object" || !/^[0-9a-f]{64}$/.test(raw.feed_key || "")) {
      throw codedError("invalid_selection", "each selection requires a lowercase Hypercore feed_key");
    }
    if (seen.has(raw.feed_key)) throw codedError("duplicate_selection", "a feed may be selected once per request");
    seen.add(raw.feed_key);
    return { ...raw };
  });
}

function expectedFor(selection, index) {
  const objectEntry = Array.isArray(selection.blocks)
    ? selection.blocks.find((item) => item && typeof item === "object" && item.index === index)
    : null;
  const digest = objectEntry?.digest ?? selection.expected_digests?.[String(index)] ?? null;
  const eventId = objectEntry?.event_id ?? selection.expected_event_ids?.[String(index)] ?? null;
  return { digest, eventId };
}

async function syncSelect(paths, request) {
  const host = request.host || "127.0.0.1";
  const port = Number(request.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw codedError("invalid_port", "peer port is required");
  const timeoutMs = Number(request.timeout_ms || 10000);
  if (!Number.isInteger(timeoutMs) || timeoutMs < 100 || timeoutMs > 120000) {
    throw codedError("invalid_timeout", "timeout_ms must be between 100 and 120000");
  }
  const selections = normalizeSelections(request);
  mkdirSafe(paths, paths.replicaRoot);
  const sessions = [];
  for (const selection of selections) {
    const storage = resolve(paths.replicaRoot, selection.feed_key);
    assertContainedPath(paths, storage, { auditTree: true });
    const core = new Hypercore(storage, Buffer.from(selection.feed_key, "hex"), {
      createIfMissing: true,
    });
    await core.ready();
    sessions.push({ selection, storage, core });
  }
  const socket = net.createConnection({ host, port });
  socket.on("error", () => {});
  let protocol = sessions[0].core.replicate(true);
  for (let index = 1; index < sessions.length; index += 1) sessions[index].core.replicate(protocol);
  protocol.on("error", () => socket.destroy());
  socket.pipe(protocol).pipe(socket);
  try {
    await withTimeout(waitForConnect(socket), timeoutMs);
    for (const session of sessions) {
      await withTimeout(session.core.update({ wait: true }), timeoutMs);
      if (session.core.length < 1) throw codedError("empty_remote_feed", "remote feed has no declaration");
    }
    let budget = request.max_blocks === undefined ? Number.POSITIVE_INFINITY : Number(request.max_blocks);
    if (!(budget === Number.POSITIVE_INFINITY || (Number.isInteger(budget) && budget >= 0))) {
      throw codedError("invalid_max_blocks", "max_blocks must be a non-negative integer");
    }
    const availableMedia = new Set(request.available_media_digests || []);
    const results = [];
    const newRecords = [];
    for (const session of sessions) {
      const { core, selection } = session;
      let desired = selection.blocks === "all"
        ? Array.from({ length: core.length }, (_, index) => index)
        : blockRequestSet({ blocks: selection.blocks || [] }, core.length);
      desired = [...new Set([0, ...desired])].sort((a, b) => a - b);
      const alreadyPresent = [];
      const downloaded = [];
      const remaining = [];
      const receipts = [];
      const unverifiedBlocks = [];
      const missingAncestry = {};
      const verifiedDesired = new Set();
      if (!(await core.has(0))) {
        await withTimeout(core.get(0), timeoutMs);
        downloaded.push(0);
      } else alreadyPresent.push(0);
      const declarationParsed = parseBlock(await core.get(0, { wait: false }));
      const declarationErrors = verifyDeclaration(declarationParsed.raw, declarationParsed.value, selection.feed_key);
      if (declarationErrors.length) {
        throw codedError("invalid_peer_declaration", "peer feed declaration failed verification", declarationErrors);
      }
      // Fetch only the selected sparse blocks first.  Application verification
      // and receipts happen in a separate pass that requires the full local
      // predecessor chain for each selected descendant.
      for (const index of desired.filter((value) => value !== 0)) {
        const has = await core.has(index);
        if (has) alreadyPresent.push(index);
        else if (budget > 0) {
          await withTimeout(core.get(index), timeoutMs);
          budget -= 1;
          downloaded.push(index);
        } else {
          remaining.push(index);
          continue;
        }
      }
      for (const index of desired.filter((value) => value !== 0 && !remaining.includes(value))) {
        const ancestry = await verifyAncestryThrough(core, declarationParsed.value, index);
        if (ancestry.invalid) {
          await core.clear(ancestry.invalid.block_index, ancestry.invalid.block_index + 1);
          throw codedError(
            "invalid_peer_event",
            `peer block ${ancestry.invalid.block_index} failed verification`,
            ancestry.invalid.errors,
          );
        }
        if (!ancestry.verified || !ancestry.target) {
          unverifiedBlocks.push(index);
          missingAncestry[String(index)] = ancestry.missing;
          continue;
        }
        const parsed = ancestry.target;
        const expected = expectedFor(selection, index);
        if (expected.digest && parsed.value.digest !== expected.digest) {
          await core.clear(index, index + 1);
          throw codedError("digest_mismatch", `selected block ${index} has an unexpected digest`);
        }
        if (expected.eventId && parsed.value.event_id !== expected.eventId) {
          await core.clear(index, index + 1);
          throw codedError("event_identity_mismatch", `selected block ${index} has an unexpected event_id`);
        }
        receipts.push({
          feed_key: selection.feed_key,
          block_index: index,
          feed_length: core.length,
          event_id: parsed.value.event_id,
          digest: parsed.value.digest,
        });
        verifiedDesired.add(index);
      }
      const missingMedia = [];
      for (const index of [...verifiedDesired].sort((a, b) => a - b)) {
        if (!(await core.has(index))) continue;
        const value = parseBlock(await core.get(index, { wait: false })).value;
        const refs = Array.isArray(value?.payload?.media) ? value.payload.media : [];
        for (const ref of refs) {
          if (ref?.digest && !availableMedia.has(ref.digest)) missingMedia.push(ref.digest);
        }
      }
      const roleStatus = remaining.length || unverifiedBlocks.length || missingMedia.length ? "partial" : "complete";
      results.push({
        feed_key: selection.feed_key,
        feed_id: declarationParsed.value.feed_id,
        feed_type: declarationParsed.value.feed_type,
        feed_length: core.length,
        status: roleStatus,
        requested_blocks: desired,
        downloaded_blocks: downloaded.sort((a, b) => a - b),
        already_present_blocks: [...new Set(alreadyPresent)].sort((a, b) => a - b),
        remaining_blocks: remaining,
        unverified_blocks: unverifiedBlocks,
        missing_ancestry: missingAncestry,
        missing_media: [...new Set(missingMedia)].sort(),
        receipts,
      });
      newRecords.push({
        role: "replica",
        feed_id: declarationParsed.value.feed_id,
        feed_type: declarationParsed.value.feed_type,
        feed_key: selection.feed_key,
        storage: safeRelative(paths, session.storage),
        created_at: declarationParsed.value.created_at,
      });
    }
    const registry = loadRegistry(paths);
    for (const record of newRecords) {
      const existing = registry.feeds.find((item) => item.role === "replica" && item.feed_key === record.feed_key);
      if (!existing) registry.feeds.push(record);
      else if (existing.feed_id !== record.feed_id || existing.feed_type !== record.feed_type) {
        throw codedError("replica_identity_conflict", "replica feed declaration conflicts with registry");
      }
    }
    saveRegistry(paths, registry);
    const partial = results.some((result) => result.status === "partial");
    return {
      ok: true,
      command: "sync-select",
      status: partial ? "partial" : "complete",
      sparse: true,
      resumed: results.some((result) => result.already_present_blocks.some((index) => index > 0)),
      peer: { host, port },
      selections: results,
      local_feed_keys: loadRegistry(paths).feeds
        .filter((record) => record.role === "replica")
        .map((record) => record.feed_key)
        .sort(),
    };
  } finally {
    socket.destroy();
    protocol.destroy();
    await Promise.all(sessions.map((session) => session.core.close().catch(() => {})));
  }
}

function normalizeCommand(request) {
  let command = String(request.command || "").trim().toLocaleLowerCase("en-US");
  if (command === "feed" && request.action) command = `feed.${request.action}`;
  command = command.replaceAll("_", "-");
  const aliases = new Map([
    ["feed-init", "feed.init"],
    ["feed.append", "feed.append"],
    ["feed-append", "feed.append"],
    ["feed.inspect", "feed.inspect"],
    ["feed-inspect", "feed.inspect"],
    ["feed.verify", "feed.verify"],
    ["feed-verify", "feed.verify"],
    ["sync.select", "sync-select"],
    ["sync_select", "sync-select"],
  ]);
  return aliases.get(command) || command;
}

async function handle(paths, request, emit) {
  if (!request || typeof request !== "object" || Array.isArray(request)) {
    throw codedError("invalid_request", "request must be a JSON object");
  }
  const command = normalizeCommand(request);
  if (command !== "doctor") ensureStateRoot(paths);
  switch (command) {
    case "doctor":
      return doctor();
    case "feed.init":
      return feedInit(paths, request);
    case "feed.append":
      return feedAppend(paths, request);
    case "feed.inspect":
      return feedInspect(paths, request);
    case "feed.verify":
      return feedVerify(paths, request);
    case "serve":
      return serve(paths, request, emit);
    case "sync-select":
      return syncSelect(paths, request);
    default:
      throw codedError("unsupported_command", "supported commands: doctor, feed init/append/inspect/verify, serve, sync-select");
  }
}

function parseScalar(value) {
  if (value === "true") return true;
  if (value === "false") return false;
  if (value === "null") return null;
  if (/^-?\d+$/.test(value)) return Number.parseInt(value, 10);
  if ((value.startsWith("{") && value.endsWith("}")) || (value.startsWith("[") && value.endsWith("]"))) {
    try {
      assertNoDuplicateJsonMembers(value);
      return JSON.parse(value);
    } catch (error) {
      if (error?.code === "duplicate_json_member") throw error;
      return value;
    }
  }
  return value;
}

function parseArgs(argv) {
  let stateRoot = null;
  let requestJson = null;
  const positional = [];
  const options = {};
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (token === "--state-root") {
      stateRoot = argv[++index];
    } else if (token === "--request-json") {
      requestJson = argv[++index];
    } else if (token.startsWith("--")) {
      const key = token.slice(2).replaceAll("-", "_");
      const next = argv[index + 1];
      if (next !== undefined && !next.startsWith("--")) options[key] = parseScalar(argv[++index]);
      else options[key] = true;
    } else positional.push(token);
  }
  let command = null;
  if (positional[0] === "feed" && positional[1]) command = `feed.${positional[1]}`;
  else if (positional.length) command = positional[0];
  let explicit = {};
  if (requestJson) {
    try {
      assertNoDuplicateJsonMembers(requestJson);
      explicit = JSON.parse(requestJson);
    } catch (error) {
      if (error?.code === "duplicate_json_member") throw error;
      throw codedError("invalid_request_json", "--request-json is not valid JSON");
    }
  }
  return {
    stateRoot,
    request: command ? { command, ...options, ...explicit } : null,
  };
}

async function readStdin() {
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
  }
  try {
    return STRICT_UTF8.decode(Buffer.concat(chunks));
  } catch {
    throw codedError("invalid_utf8", "stdin is not valid UTF-8");
  }
}

function emit(value) {
  // Keep one response on one physical JSONL line. JSON.stringify leaves these
  // valid Unicode characters literal, while Python's str.splitlines treats
  // them as record separators.
  const line = stringifyJsonValue(value)
    .replaceAll("\u0085", "\\u0085")
    .replaceAll("\u2028", "\\u2028")
    .replaceAll("\u2029", "\\u2029");
  process.stdout.write(`${line}\n`);
}

function errorResponse(error) {
  return {
    ok: false,
    error: {
      code: error?.code || "hypercore_error",
      message: error?.message || "Hypercore command failed",
      ...(error?.details === undefined ? {} : { details: error.details }),
    },
  };
}

async function main() {
  const parsed = parseArgs(process.argv.slice(2));
  if (!parsed.stateRoot) throw codedError("state_root_required", "usage requires --state-root PATH");
  const paths = statePaths(parsed.stateRoot);
  if (parsed.request) {
    const response = await handle(paths, parsed.request, emit);
    if (response !== null) emit(response);
    return;
  }
  const input = await readStdin();
  const lines = input.split(/\r?\n/).filter((line) => line.trim());
  if (!lines.length) throw codedError("request_required", "provide a JSON request on stdin");
  for (const line of lines) {
    let request;
    try {
      assertNoDuplicateJsonMembers(line);
      request = JSON.parse(line);
    } catch (error) {
      emit(
        errorResponse(
          error?.code === "duplicate_json_member"
            ? error
            : codedError("invalid_json", "stdin line is not valid JSON"),
        ),
      );
      process.exitCode = 1;
      continue;
    }
    try {
      const response = await handle(paths, request, emit);
      if (response !== null) emit(response);
    } catch (error) {
      emit(errorResponse(error));
      process.exitCode = 1;
    }
  }
}

main().catch((error) => {
  emit(errorResponse(error));
  process.exitCode = 1;
});
