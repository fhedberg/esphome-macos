#include "host_ble.h"

#ifdef USE_HOST

#ifdef USE_BLE_GATT_CLIENT
#include "esphome/components/bluetooth_connection/bluetooth_connection_host.h"
#endif
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

#include <algorithm>
#include <cerrno>
#include <csignal>
#include <cstring>
#include <fcntl.h>
#include <spawn.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

namespace esphome::host_ble {

using ble_device_base::ScannerState;

ESPHOME_LOG_TAG(TAG, "host_ble");

void HostBLE::setup() {
  this->start_helper_();
  this->set_interval(RESTART_INTERVAL_ID, 30000, [this]() {
    if (!this->stopping_ && this->child_pid_ < 0)
      this->start_helper_();
  });
}

void HostBLE::start_helper_() {
  this->set_scanner_state_(ScannerState::STARTING);
  int descriptors[2];
  if (socketpair(AF_UNIX, SOCK_STREAM, 0, descriptors) != 0) {
    ESP_LOGE(TAG, "Cannot create helper socket: %s", std::strerror(errno));
    this->set_scanner_state_(ScannerState::FAILED);
    this->status_set_warning();
    return;
  }
  for (auto &descriptor : descriptors) {
    if (descriptor > STDERR_FILENO)
      continue;
    const int replacement = fcntl(descriptor, F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
    if (replacement < 0) {
      close(descriptors[0]);
      close(descriptors[1]);
      ESP_LOGE(TAG, "Cannot duplicate helper socket: %s", std::strerror(errno));
      this->set_scanner_state_(ScannerState::FAILED);
      this->status_set_warning();
      return;
    }
    close(descriptor);
    descriptor = replacement;
  }
  bool configured = fcntl(descriptors[0], F_SETFD, FD_CLOEXEC) == 0 &&
                    fcntl(descriptors[1], F_SETFD, FD_CLOEXEC) == 0 && fcntl(descriptors[0], F_SETFL, O_NONBLOCK) == 0;
#ifdef SO_NOSIGPIPE
  int enabled = 1;
  configured = configured && setsockopt(descriptors[0], SOL_SOCKET, SO_NOSIGPIPE, &enabled, sizeof(enabled)) == 0;
#endif
  if (!configured) {
    close(descriptors[0]);
    close(descriptors[1]);
    ESP_LOGE(TAG, "Cannot configure helper socket: %s", std::strerror(errno));
    this->set_scanner_state_(ScannerState::FAILED);
    this->status_set_warning();
    return;
  }
  posix_spawn_file_actions_t actions;
  int result = posix_spawn_file_actions_init(&actions);
  if (result != 0) {
    close(descriptors[0]);
    close(descriptors[1]);
    ESP_LOGE(TAG, "Cannot prepare helper: %s", std::strerror(result));
    this->set_scanner_state_(ScannerState::FAILED);
    this->status_set_warning();
    return;
  }
  result = posix_spawn_file_actions_adddup2(&actions, descriptors[1], STDIN_FILENO);
  if (result == 0)
    result = posix_spawn_file_actions_adddup2(&actions, descriptors[1], STDOUT_FILENO);
  if (result == 0)
    result = posix_spawn_file_actions_addclose(&actions, descriptors[0]);
  if (result == 0 && descriptors[1] > STDERR_FILENO)
    result = posix_spawn_file_actions_addclose(&actions, descriptors[1]);
  char *arguments[] = {this->python_executable_.data(), const_cast<char *>("-u"), this->helper_path_.data(),
                       this->use_bdaddr_ ? const_cast<char *>("--use-bdaddr") : nullptr, nullptr};
  if (result == 0)
    result = posix_spawnp(&this->child_pid_, arguments[0], &actions, nullptr, arguments, environ);
  posix_spawn_file_actions_destroy(&actions);
  close(descriptors[1]);
  if (result != 0) {
    close(descriptors[0]);
    this->child_pid_ = -1;
    ESP_LOGE(TAG, "Cannot start Bluetooth helper: %s", std::strerror(result));
    this->set_scanner_state_(ScannerState::FAILED);
    this->status_set_warning();
    return;
  }
  this->socket_fd_ = descriptors[0];
  this->receive_buffer_.clear();
  this->transmit_buffer_.clear();
  this->transmit_offset_ = 0;
  this->ready_ = false;
  this->set_timeout(STARTUP_TIMEOUT_ID, 120000, [this]() { this->fail_helper_("Bluetooth helper startup timed out"); });
}

bool HostBLE::send_command(JsonDocument &document) {
  if (!this->ready_ || this->socket_fd_ < 0 || document.overflowed())
    return false;
  const size_t length = measureJson(document);
  if (length + 1 > MAX_BUFFER_SIZE - (this->transmit_buffer_.size() - this->transmit_offset_)) {
    ESP_LOGE(TAG, "Bluetooth helper command queue is full");
    return false;
  }
  if (this->transmit_offset_ != 0) {
    this->transmit_buffer_.erase(0, this->transmit_offset_);
    this->transmit_offset_ = 0;
  }
  serializeJson(document, this->transmit_buffer_);
  this->transmit_buffer_.push_back('\n');
  return true;
}

void HostBLE::flush_commands_() {
  size_t remaining = MAX_IO_PER_LOOP;
  while (this->socket_fd_ >= 0 && this->transmit_offset_ < this->transmit_buffer_.size() && remaining != 0) {
    const size_t length = std::min(remaining, this->transmit_buffer_.size() - this->transmit_offset_);
    int flags = 0;
#ifdef MSG_NOSIGNAL
    flags = MSG_NOSIGNAL;
#endif
    const ssize_t sent = send(this->socket_fd_, this->transmit_buffer_.data() + this->transmit_offset_, length, flags);
    if (sent < 0) {
      if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)
        return;
      this->fail_helper_("Bluetooth helper write failed");
      return;
    }
    if (sent == 0)
      return;
    this->transmit_offset_ += sent;
    remaining -= sent;
  }
  if (this->transmit_offset_ == this->transmit_buffer_.size()) {
    this->transmit_buffer_.clear();
    this->transmit_offset_ = 0;
  }
}

void HostBLE::read_events_() {
  std::array<char, 8192> buffer;
  size_t remaining = MAX_IO_PER_LOOP;
  while (this->socket_fd_ >= 0 && remaining != 0) {
    const ssize_t received = recv(this->socket_fd_, buffer.data(), std::min(buffer.size(), remaining), 0);
    if (received < 0) {
      if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)
        return;
      this->fail_helper_("Bluetooth helper read failed");
      return;
    }
    if (received == 0) {
      this->fail_helper_("Bluetooth helper exited");
      return;
    }
    remaining -= received;
    this->receive_buffer_.append(buffer.data(), received);
    if (this->receive_buffer_.size() > MAX_BUFFER_SIZE) {
      this->fail_helper_("Bluetooth helper message exceeds buffer limit");
      return;
    }
    size_t consumed = 0;
    size_t newline;
    while ((newline = this->receive_buffer_.find('\n', consumed)) != std::string::npos) {
      JsonDocument document;
      const auto error = deserializeJson(document, this->receive_buffer_.data() + consumed, newline - consumed);
      if (error || !document.is<JsonObject>()) {
        this->fail_helper_("Invalid Bluetooth helper message");
        return;
      }
      this->handle_event_(document.as<JsonObject>());
      if (this->socket_fd_ < 0)
        return;
      consumed = newline + 1;
    }
    this->receive_buffer_.erase(0, consumed);
  }
}

void HostBLE::handle_event_(JsonObject event) {
  const char *kind = event["event"] | "";
  if (std::strcmp(kind, "ready") == 0) {
    if ((event["version"] | 0) != 1) {
      this->fail_helper_("Unsupported Bluetooth helper protocol version");
      return;
    }
    this->ready_ = true;
    this->cancel_timeout(STARTUP_TIMEOUT_ID);
    this->status_clear_warning();
    ESP_LOGI(TAG, "Bluetooth helper ready");
  } else if (std::strcmp(kind, "scan") == 0) {
    const bool running = event["running"] | false;
    this->set_scanner_state_(running ? ScannerState::RUNNING : ScannerState::STOPPED);
    ESP_LOGI(TAG, "Bluetooth scanner %s", running ? "running" : "stopped");
  } else if (std::strcmp(kind, "advertisement") == 0) {
    if (this->ready_)
      this->handle_advertisement_(event);
  } else if (std::strcmp(kind, "error") == 0) {
    const bool powered_off = std::strcmp(event["reason"] | "", "powered_off") == 0;
    this->fail_helper_(event["message"] | "Bluetooth helper failed", powered_off);
  } else if (std::strcmp(kind, "warning") == 0) {
    ESP_LOGW(TAG, "%s", event["message"] | "Bluetooth helper warning");
#ifdef USE_BLE_GATT_CLIENT
  } else if (event["slot"].is<unsigned>()) {
    const unsigned slot = event["slot"];
    if (slot < this->clients_.size() && this->clients_[slot] != nullptr)
      this->clients_[slot]->on_bridge_event(event);
#endif
  }
}

void HostBLE::handle_advertisement_(JsonObject event) {
  const char *address = event["address"] | "";
  const char *encoded = event["data"] | "";
  const size_t length = std::strlen(encoded);
  std::array<uint8_t, 62> data;
  uint8_t mac[MAC_ADDRESS_SIZE];
  if (std::strlen(address) != 12 || !parse_hex(address, mac, sizeof(mac)) || length > data.size() * 2 ||
      length % 2 != 0 || parse_hex(encoded, length, data.data(), length / 2) != length || !event["rssi"].is<int>()) {
    ESP_LOGW(TAG, "Invalid Bluetooth advertisement from helper");
    return;
  }
  const int rssi = event["rssi"];
  if (rssi < -127 || rssi > 127)
    return;
  const uint8_t address_type = event["addr_type"] | 0;
  std::reverse(std::begin(mac), std::end(mac));
  const uint64_t packed_address = ble_device_base::mac_lsb_first_to_uint64(mac);
  if (this->raw_callback_.is_set()) {
    this->raw_callback_.invoke(
        {packed_address, data.data(), static_cast<uint16_t>(length / 2), static_cast<int8_t>(rssi), address_type});
  }
#ifdef ESPHOME_BLE_DEVICE_BASE_LISTENER_COUNT
  ble_device_base::ESPBTDevice device;
  device.from_scan_result(mac, rssi, address_type, data.data(), length / 2);
  for (auto *listener : this->listeners_)
    listener->parse_device(device);
#endif
}

void HostBLE::close_socket_() {
  if (this->socket_fd_ >= 0) {
    close(this->socket_fd_);
    this->socket_fd_ = -1;
  }
  this->receive_buffer_.clear();
  this->transmit_buffer_.clear();
  this->transmit_offset_ = 0;
}

void HostBLE::fail_helper_(const char *reason, bool powered_off) {
  if (!this->stopping_) {
    // The warning flag logs only on transition and clears when the helper
    // is ready. Avoid repeating a power-off message on every retry.
    if (!powered_off)
      ESP_LOGE(TAG, "%s", reason);
    this->status_set_warning(reason);
  }
  this->ready_ = false;
  this->set_scanner_state_(this->stopping_ || powered_off ? ScannerState::STOPPED : ScannerState::FAILED);
  this->cancel_timeout(STARTUP_TIMEOUT_ID);
  this->close_socket_();
#ifdef USE_BLE_GATT_CLIENT
  for (auto *client : this->clients_) {
    if (client != nullptr)
      client->on_bridge_lost();
  }
#endif
  if (this->child_pid_ > 0) {
    kill(this->child_pid_, SIGTERM);
    this->set_timeout(KILL_TIMEOUT_ID, 5000, [this]() {
      if (this->child_pid_ > 0)
        kill(this->child_pid_, SIGKILL);
    });
  }
}

void HostBLE::reap_helper_() {
  if (this->child_pid_ <= 0)
    return;
  int status;
  const pid_t result = waitpid(this->child_pid_, &status, WNOHANG);
  if (result == this->child_pid_ || (result < 0 && errno == ECHILD)) {
    this->child_pid_ = -1;
    this->cancel_timeout(KILL_TIMEOUT_ID);
    if (this->socket_fd_ >= 0)
      this->fail_helper_("Bluetooth helper process stopped");
  }
}

void HostBLE::loop() {
  this->flush_commands_();
  this->read_events_();
  this->reap_helper_();
}

uint8_t HostBLE::register_client(bluetooth_connection::HostGattClient *client) {
#ifdef USE_BLE_GATT_CLIENT
  for (size_t slot = 0; slot < this->clients_.size(); slot++) {
    if (this->clients_[slot] == nullptr) {
      this->clients_[slot] = client;
      return slot;
    }
  }
#endif
  return 0xFF;
}

void HostBLE::register_listener(ble_device_base::ESPBTDeviceListener *listener) {
#ifdef ESPHOME_BLE_DEVICE_BASE_LISTENER_COUNT
  this->listeners_.push_back(listener);
#endif
}

void HostBLE::get_adapter_mac(uint8_t *mac) { get_mac_address_raw(mac); }

void HostBLE::set_scanner_state_(ScannerState state) {
  this->scanner_state_ = state;
  if (this->scanner_state_callback_.is_set())
    this->scanner_state_callback_.invoke(state);
}

bool HostBLE::request_scan_mode(bool active) {
  // A mode request always gets a state reply. CoreBluetooth stays active.
  this->set_scanner_state_(this->scanner_state_);
  return active;
}

void HostBLE::on_shutdown() {
  this->stopping_ = true;
  this->set_scanner_state_(ScannerState::STOPPING);
  this->cancel_interval(RESTART_INTERVAL_ID);
  this->cancel_timeout(STARTUP_TIMEOUT_ID);
  JsonDocument command;
  command["op"] = "shutdown";
  this->send_command(command);
  this->flush_commands_();
}

bool HostBLE::teardown() {
  this->loop();
  return this->child_pid_ < 0;
}

void HostBLE::on_powerdown() {
  this->close_socket_();
  if (this->child_pid_ > 0) {
    kill(this->child_pid_, SIGKILL);
    int status;
    while (waitpid(this->child_pid_, &status, 0) < 0 && errno == EINTR) {
    }
    this->child_pid_ = -1;
  }
}

void HostBLE::dump_config() {
  ESP_LOGCONFIG(TAG, "macOS Bluetooth:\n  Python: %s\n  Helper: %s\n  Address mode: %s",
                this->python_executable_.c_str(), this->helper_path_.c_str(),
                this->use_bdaddr_ ? LOG_STR_LITERAL("MAC (undocumented API)") : LOG_STR_LITERAL("synthetic UUID"));
}

}  // namespace esphome::host_ble

#endif
