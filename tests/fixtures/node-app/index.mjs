export function setting() {
  const value = process.env.EXAMPLE_SETTING;
  if (!value) throw new Error("EXAMPLE_SETTING is missing");
  return value;
}

console.log(setting());
