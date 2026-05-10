import { buildArgv } from "./command";
import type { CliCommand } from "../types";

const command: CliCommand = {
  path_str: "sb serve",
  description: "Serve the UI",
  effect: "side_effecting",
  help: "",
  examples: [],
  arguments: [],
  flags: [
    {
      name: "port",
      flags: ["--port"],
      help: "Port",
      type: "integer",
      default: 8765,
      required: false,
      multiple: false,
      choices: [],
      is_bool_flag: false,
      is_flag: false,
    },
    {
      name: "no_auth",
      flags: ["--no-auth"],
      help: "No auth",
      type: "boolean",
      default: false,
      required: false,
      multiple: false,
      choices: [],
      is_bool_flag: true,
      is_flag: true,
    },
  ],
};

describe("buildArgv", () => {
  it("serializes boolean and scalar flags", () => {
    expect(buildArgv(command, { port: 9999, no_auth: true })).toEqual([
      "serve",
      "--port",
      "9999",
      "--no-auth",
    ]);
  });

  it("omits empty values", () => {
    expect(buildArgv(command, {})).toEqual(["serve"]);
  });
});
