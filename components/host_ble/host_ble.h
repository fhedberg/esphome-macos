#pragma once

#ifdef USE_HOST

#include "esphome/components/ble_device_base/ble_hub.h"
#include "esphome/components/json/json_util.h"
#include "esphome/core/component.h"

#include <array>
#include <string>
#include <sys/types.h>

namespace esphome::bluetooth_connection {
class HostGattClient;
}

namespace esphome::host_ble {

class HostBLE final : public Component {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  void on_shutdown() override;
  bool teardown() override;
  void on_powerdown() override;
  float get_setup_priority() const override { return setup_priority::AFTER_WIFI; }
  void set_python_executable(const std::string &path) { this->python_executable_ = path; }
  void set_helper_path(const std::string &path) { this->helper_path_ = path; }
  void set_use_bdaddr(bool use_bdaddr) { this->use_bdaddr_ = use_bdaddr; }
  bool send_command(JsonDocument &document);
  uint8_t register_client(bluetooth_connection::HostGattClient *client);
  void register_listener(ble_device_base::ESPBTDeviceListener *listener);
  void set_raw_advertisement_callback(ble_device_base::RawAdvertisementCallback callback) {
    this->raw_callback_ = callback;
  }
  static constexpr ble_device_base::HubCapabilities get_capabilities() {
    return {.active_scan = true,
            .merges_scan_response = true,
#ifdef USE_BLE_GATT_CLIENT
            .gatt = true,
#else
            .gatt = false,
#endif
            .scan_mode_switch = false};
  }
  void get_adapter_mac(uint8_t *mac);
  bool scan_running() const { return this->scanner_state_ == ble_device_base::ScannerState::RUNNING; }
  bool scan_active() const { return true; }
  bool request_scan_mode(bool active);
  ble_device_base::ScannerState get_scanner_state() const { return this->scanner_state_; }
  void set_scanner_state_callback(ble_device_base::ScannerStateCallback callback) {
    this->scanner_state_callback_ = callback;
  }

 protected:
  void start_helper_();
  void set_scanner_state_(ble_device_base::ScannerState state);
  void fail_helper_(const char *reason, bool powered_off = false);
  void flush_commands_();
  void read_events_();
  void handle_event_(JsonObject event);
  void handle_advertisement_(JsonObject event);
  void reap_helper_();
  void close_socket_();

  static constexpr uint32_t STARTUP_TIMEOUT_ID = 0;
  static constexpr uint32_t RESTART_INTERVAL_ID = 1;
  static constexpr uint32_t KILL_TIMEOUT_ID = 2;
  static constexpr size_t MAX_BUFFER_SIZE = 1024 * 1024;
  static constexpr size_t MAX_IO_PER_LOOP = 64 * 1024;
  std::string python_executable_;
  std::string helper_path_;
  std::string receive_buffer_;
  std::string transmit_buffer_;
  size_t transmit_offset_{0};
  ble_device_base::RawAdvertisementCallback raw_callback_{};
#ifdef ESPHOME_BLE_DEVICE_BASE_LISTENER_COUNT
  StaticVector<ble_device_base::ESPBTDeviceListener *, ESPHOME_BLE_DEVICE_BASE_LISTENER_COUNT> listeners_;
#endif
#ifdef USE_BLE_GATT_CLIENT
  std::array<bluetooth_connection::HostGattClient *, ESPHOME_BLE_GATT_CLIENT_COUNT> clients_{};
#endif
  pid_t child_pid_{-1};
  int socket_fd_{-1};
  bool ready_{false};
  ble_device_base::ScannerState scanner_state_{ble_device_base::ScannerState::IDLE};
  ble_device_base::ScannerStateCallback scanner_state_callback_{};
  bool use_bdaddr_{true};
  bool stopping_{false};
};

}  // namespace esphome::host_ble

#endif
