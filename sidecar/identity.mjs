#!/usr/bin/env node
/**
 * Persistent Ed25519 identity boundary for Hapa Language.
 *
 * Protocol: one JSON object per stdin line, one JSON response per line.  The
 * only supported filesystem argument is --state-root.  Private key material is
 * never returned, logged, or accepted in a request.
 */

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
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { dirname, resolve } from "node:path";
import process from "node:process";
import readline from "node:readline";

const ALGORITHM = "Ed25519";
const args = process.argv.slice(2);
const rootIndex = args.indexOf("--state-root");
if (rootIndex < 0 || rootIndex + 1 >= args.length || args.length !== 2) {
  process.stderr.write("usage: identity.mjs --state-root PATH\n");
  process.exit(2);
}

const stateRoot = resolve(args[rootIndex + 1]);
const identityRoot = resolve(stateRoot, "identity");
const privatePath = resolve(identityRoot, "ed25519-private.pem");
const publicPath = resolve(identityRoot, "ed25519-public.pem");

function assertRegularOwnedPath(path) {
  if (!existsSync(path)) return;
  const stats = lstatSync(path);
  if (!stats.isFile() || stats.isSymbolicLink()) {
    throw codedError("unsafe_key_path", "identity key path is not a regular file");
  }
}

function codedError(code, message) {
  const error = new Error(message);
  error.code = code;
  return error;
}

function atomicPrivateWrite(path, data) {
  mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
  chmodSync(dirname(path), 0o700);
  const temporary = `${path}.tmp-${process.pid}-${Date.now()}`;
  try {
    writeFileSync(temporary, data, { encoding: "utf8", flag: "wx", mode: 0o600 });
    chmodSync(temporary, 0o600);
    renameSync(temporary, path);
    chmodSync(path, 0o600);
  } finally {
    if (existsSync(temporary)) rmSync(temporary, { force: true });
  }
}

function ensureIdentity() {
  mkdirSync(identityRoot, { recursive: true, mode: 0o700 });
  chmodSync(identityRoot, 0o700);
  assertRegularOwnedPath(privatePath);
  assertRegularOwnedPath(publicPath);

  const privateExists = existsSync(privatePath);
  const publicExists = existsSync(publicPath);
  if (privateExists !== publicExists) {
    throw codedError(
      "incomplete_identity",
      "identity recovery is required; one key file is missing",
    );
  }
  if (!privateExists) {
    const { privateKey, publicKey } = generateKeyPairSync("ed25519");
    const privatePem = privateKey.export({ type: "pkcs8", format: "pem" });
    const publicPem = publicKey.export({ type: "spki", format: "pem" });
    atomicPrivateWrite(privatePath, privatePem);
    atomicPrivateWrite(publicPath, publicPem);
  } else {
    chmodSync(privatePath, 0o600);
    chmodSync(publicPath, 0o600);
  }
  return loadIdentity();
}

function loadIdentity() {
  assertRegularOwnedPath(privatePath);
  assertRegularOwnedPath(publicPath);
  if (!existsSync(publicPath)) {
    throw codedError("identity_unavailable", "identity has not been initialized");
  }
  const publicKey = createPublicKey(readFileSync(publicPath, "utf8"));
  const publicDer = publicKey.export({ type: "spki", format: "der" });
  const fingerprint = createHash("sha256").update(publicDer).digest("hex");
  return {
    algorithm: ALGORITHM,
    keyId: `ed25519:sha256:${fingerprint}`,
    nodeId: `hapa:node:${fingerprint.slice(0, 32)}`,
    publicKey: Buffer.from(publicDer).toString("base64"),
  };
}

function publicResponse(identity) {
  return {
    ok: true,
    algorithm: identity.algorithm,
    key_id: identity.keyId,
    node_id: identity.nodeId,
    public_key: identity.publicKey,
  };
}

function decodeMessage(command) {
  if (typeof command.message_base64 === "string") {
    return Buffer.from(command.message_base64, "base64");
  }
  if (typeof command.message === "string") {
    return Buffer.from(command.message, "utf8");
  }
  throw codedError("invalid_message", "message_base64 or message is required");
}

function handle(command) {
  if (!command || typeof command !== "object" || Array.isArray(command)) {
    throw codedError("invalid_request", "request must be a JSON object");
  }
  switch (command.command) {
    case "init": {
      return publicResponse(ensureIdentity());
    }
    case "show": {
      return publicResponse(loadIdentity());
    }
    case "sign": {
      const identity = ensureIdentity();
      assertRegularOwnedPath(privatePath);
      const privateKey = createPrivateKey(readFileSync(privatePath, "utf8"));
      const signature = edSign(null, decodeMessage(command), privateKey);
      return {
        ...publicResponse(identity),
        signature: signature.toString("base64"),
      };
    }
    case "verify": {
      if (typeof command.signature !== "string" || !command.signature) {
        throw codedError("invalid_signature", "signature is required");
      }
      const identity = command.public_key
        ? (() => {
            const publicDer = Buffer.from(command.public_key, "base64");
            const fingerprint = createHash("sha256").update(publicDer).digest("hex");
            return {
              algorithm: ALGORITHM,
              keyId: `ed25519:sha256:${fingerprint}`,
              nodeId: `hapa:node:${fingerprint.slice(0, 32)}`,
              publicKey: command.public_key,
            };
          })()
        : loadIdentity();
      const publicKey = createPublicKey({
        key: Buffer.from(identity.publicKey, "base64"),
        type: "spki",
        format: "der",
      });
      let valid = false;
      try {
        valid = edVerify(
          null,
          decodeMessage(command),
          publicKey,
          Buffer.from(command.signature, "base64"),
        );
      } catch {
        valid = false;
      }
      return { ...publicResponse(identity), valid };
    }
    default:
      throw codedError("unsupported_command", "unsupported identity command");
  }
}

const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
for await (const line of input) {
  if (!line.trim()) continue;
  let response;
  try {
    response = handle(JSON.parse(line));
  } catch (error) {
    response = {
      ok: false,
      error: {
        code: error?.code || "identity_error",
        message: error?.message || "identity command failed",
      },
    };
  }
  process.stdout.write(`${JSON.stringify(response)}\n`);
}

