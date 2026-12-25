namespace "default" {
  capabilities = ["list-jobs", "read-job", "read-logs"]
}

node {
  policy = "read"
}
