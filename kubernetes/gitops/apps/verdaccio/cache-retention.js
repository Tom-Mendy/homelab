const fs = require("node:fs");
const path = require("node:path");

const storage = "/verdaccio/storage";
const maxIdleMs = 7 * 24 * 60 * 60 * 1000;
const sweepIntervalMs = 5 * 60 * 1000;

class CacheRetention {
  constructor(_config, { logger }) {
    this.logger = logger;
    this.active = new Map();
  }

  expire(file, cutoff) {
    if (this.active.has(file)) return;
    try {
      const stat = fs.lstatSync(file);
      if (stat.isFile() && stat.mtimeMs <= cutoff) fs.unlinkSync(file);
    } catch (error) {
      if (error.code !== "ENOENT") this.logger.warn({ err: error, file }, "Cache eviction failed");
    }
  }

  async sweep(directory, cutoff, depth = 0) {
    for await (const entry of await fs.promises.opendir(directory)) {
      const file = path.join(directory, entry.name);
      if (entry.isDirectory() && depth < 2) {
        await this.sweep(file, cutoff, depth + 1);
      } else if (entry.isFile() && file.endsWith(".tgz")) {
        this.expire(file, cutoff);
      }
    }
  }

  register_middlewares(app) {
    app.use((request, response, next) => {
      if (request.method !== "GET") return next();

      const match = request.path.match(/^\/((?:@[a-z0-9._~-]+\/)?[a-z0-9_~-][a-z0-9._~-]*)\/-\/([a-z0-9_~-][a-z0-9._~+-]*\.tgz)$/i);
      if (!match) return next();

      const [, packageName, archive] = match;
      const file = path.join(storage, packageName, archive);
      this.expire(file, Date.now() - maxIdleMs);
      this.active.set(file, (this.active.get(file) ?? 0) + 1);

      response.once("finish", () => {
        if (response.statusCode !== 200 && response.statusCode !== 206) return;
        const now = new Date();
        try {
          fs.utimesSync(file, now, now);
        } catch (error) {
          if (error.code !== "ENOENT") this.logger.warn({ err: error, file }, "Recording cache access failed");
        }
      });
      response.once("close", () => {
        const remaining = this.active.get(file) - 1;
        if (remaining) this.active.set(file, remaining);
        else this.active.delete(file);
      });
      next();
    });

    const runSweep = async () => {
      try {
        await this.sweep(storage, Date.now() - maxIdleMs);
      } catch (error) {
        this.logger.warn({ err: error }, "Cache sweep failed");
      } finally {
        setTimeout(runSweep, sweepIntervalMs).unref();
      }
    };
    setTimeout(runSweep, 0).unref();
  }
}

module.exports = function cacheRetention(config, options) {
  return new CacheRetention(config, options);
};
