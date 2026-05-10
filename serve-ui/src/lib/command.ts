import type { CliArgument, CliCommand, CliFlag } from "../types";

function isEmptyValue(value: unknown) {
  return value === undefined || value === null || value === "";
}

function pushOption(argv: string[], flag: CliFlag, value: unknown) {
  const token = flag.flags[0];
  if (flag.is_bool_flag) {
    if (value) {
      argv.push(token);
    }
    return;
  }
  if (isEmptyValue(value)) {
    return;
  }
  if (flag.multiple && Array.isArray(value)) {
    value.filter((item) => !isEmptyValue(item)).forEach((item) => {
      argv.push(token, String(item));
    });
    return;
  }
  argv.push(token, String(value));
}

function pushArgument(argv: string[], argument: CliArgument, value: unknown) {
  if (isEmptyValue(value)) {
    if (argument.required) {
      throw new Error(`Missing required argument: ${argument.name}`);
    }
    return;
  }
  if (Array.isArray(value)) {
    value.filter((item) => !isEmptyValue(item)).forEach((item) => argv.push(String(item)));
    return;
  }
  argv.push(String(value));
}

export function buildArgv(command: CliCommand, values: Record<string, unknown>): string[] {
  const argv = command.path_str.split(" ").slice(1);
  command.flags.forEach((flag) => pushOption(argv, flag, values[flag.name]));
  command.arguments.forEach((argument) => pushArgument(argv, argument, values[argument.name]));
  return argv;
}
