name      = "server"
bind_addr = "127.0.0.1"

addresses {
  rpc = "192.0.2.10"
}

advertise {
  http = "192.0.2.10"
  rpc  = "192.0.2.10"
  serf = "192.0.2.10"
}

client {
  network_interface        = "eth0"
  preferred_address_family = "ipv4"

  reserved {
    cores  = "0-3"
    memory = 32768
  }
}

plugin "nomad-device-nvidia" {
  config {
    enabled         = true
    ignored_gpu_ids = []
  }
}
