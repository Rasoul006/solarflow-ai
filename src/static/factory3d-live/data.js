// Live data for the 3D dashboard.
//
// The page in ../factory3d-daily runs on sample data when opened on its own. The
// controller serves this file in place of its data.js (see factory_page in
// src/controller.py), so the same page shows and controls the real factory.

import { LiveFactory } from "/static/factory3d-daily/data.js";

export { LiveFactory, addHours, iso } from "/static/factory3d-daily/data.js";

// app.js creates its data source under this name.
export class SampleFactory extends LiveFactory {
  async send(method, path, body) {
    if (path !== "/solar/sync") return super.send(method, path, body);
    // The page syncs the solar meter before it draws anything. A missing
    // forecast must not leave the page empty; the meter keeps its last value.
    try {
      return await super.send(method, path, body);
    } catch (error) {
      console.warn(error);
      return {};
    }
  }
}
