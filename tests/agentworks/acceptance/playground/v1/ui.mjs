export function render(tasks, filter = "all") {
  return tasks.map(task => task.title).join("\n")
}
