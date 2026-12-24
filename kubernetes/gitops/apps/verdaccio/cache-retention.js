const fs = require("node:fs");
const path = require("node:path");

const storage = "/verdaccio/storage";
const maxIdleMs = 7 * 24 * 60 * 60 * 1000;
const touchIntervalMs = 60 * 60 * 1000;
const initialSweepDelayMs = 60 * 1000;
const sweepIntervalMs = 60 * 60 * 1000;
const tarballPattern = /^\/((?:@[a-z0-9._~-]+\/)?[a-z0-9_~-][a-z0-9._~-]*)\/-\/([a-z0-9_~-][a-z0-9._~+-]*\.tgz)$/i;

class CacheRetention {
  constructor(config = {}, { logger }) {
    this.logger = logger;
    this.storage = config.storage || storage;
    this.maxIdleMs = config.maxIdleMs ?? maxIdleMs;
    this.touchIntervalMs = config.touchIntervalMs ?? touchIntervalMs;
    this.initialSweepDelayMs = config.initialSweepDelayMs ?? initialSweepDelayMs;
    this.sweepIntervalMs = config.sweepIntervalMs ?? sweepIntervalMs;
    this.active = new Map();
    this.lastTouched = new Map();
  }

  async expire(file, cutoff) {
    if (this.active.has(file)) return false;
    try {
      const stat = await fs.promises.lstat(file);
      if (stat.isFile() && stat.mtimeMs <= cutoff) {
        await fs.promises.unlink(file);
        this.lastTouched.delete(file);
        return true;
      }
      if (stat.isFile()) {
        this.lastTouched.set(file, stat.mtimeMs);
      }
    } catch (error) {
      if (error.code === "ENOENT") {
        this.lastTouched.delete(file);
      } else {
        this.logger.warn({ err: error, file }, "Cache eviction failed");
      }
    }
    return false;
  }

  async sweep(directory, cutoff, depth = 0) {
    let dir;
    try {
      dir = await fs.promises.opendir(directory);
    } catch (error) {
      if (error.code === "ENOENT") return;
      throw error;
    }
    for await (const entry of dir) {
      const file = path.join(directory, entry.name);
      if (entry.isDirectory() && depth < 2) {
        await this.sweep(file, cutoff, depth + 1);
      } else if (entry.isFile() && file.endsWith(".tgz")) {
        await this.expire(file, cutoff);
      }
    }
  }

  touch(file) {
    const nowMs = Date.now();
    const previous = this.lastTouched.get(file);
    if (previous !== undefined && nowMs - previous < this.touchIntervalMs) {
      return;
    }
    this.lastTouched.set(file, nowMs);
    const now = new Date(nowMs);
    fs.promises.utimes(file, now, now).catch((error) => {
      if (error.code === "ENOENT") {
        this.lastTouched.delete(file);
      } else {
        this.logger.warn({ err: error, file }, "Recording cache access failed");
      }
    });
  }

  register_middlewares(app) {
    app.use((request, response, next) => {
      if (request.method !== "GET") return next();

      const match = request.path.match(tarballPattern);
      if (!match) return next();

      const [, packageName, archive] = match;
      const file = path.join(this.storage, packageName, archive);
      const cutoff = Date.now() - this.maxIdleMs;

      const proceed = () => {
        if (response.destroyed) return;
        this.active.set(file, (this.active.get(file) ?? 0) + 1);
        let released = false;
        const release = () => {
          if (released) return;
          released = true;
          const remaining = (this.active.get(file) ?? 1) - 1;
          if (remaining > 0) this.active.set(file, remaining);
          else this.active.delete(file);
        };
        response.once("finish", () => {
          if (response.statusCode === 200 || response.statusCode === 206) {
            this.touch(file);
          }
          release();
        });
        response.once("close", release);
        next();
      };

      const knownTouched = this.lastTouched.get(file);
      if (knownTouched !== undefined && knownTouched > cutoff) {
        proceed();
        return;
      }

      this.expire(file, cutoff).then(proceed, proceed);
    });

    const runSweep = async () => {
      try {
        await this.sweep(this.storage, Date.now() - this.maxIdleMs);
      } catch (error) {
        this.logger.warn({ err: error }, "Cache sweep failed");
      } finally {
        setTimeout(runSweep, this.sweepIntervalMs).unref();
      }
    };
    setTimeout(runSweep, this.initialSweepDelayMs).unref();
  }
}

module.exports = function cacheRetention(config, options) {
  return new CacheRetention(config, options);
};
