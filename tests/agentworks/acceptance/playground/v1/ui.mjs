// Adapted for agentworks. See NOTICE.
export function render(tasks, filter = "all") {
  return tasks.map(task => task.title).join("\n")
}
