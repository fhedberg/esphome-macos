#include "bluetooth_connection_host.h"

#if defined(USE_HOST_BLE) && defined(USE_BLE_GATT_CLIENT)

#include "esphome/components/host_ble/host_ble.h"
#include "esphome/core/log.h"

#include <algorithm>
#include <array>
#include <cerrno>
#include <cinttypes>
#include <cstdio>
#include <cstring>
#include <limits>

namespace esphome::bluetooth_connection {

using ble_device_base::GATT_ERR_NOT_CONNECTED;
using ble_device_base::GATT_ERR_UNLIKELY;

ESPHOME_LOG_TAG(TAG, "bluetooth_connection.host");
static constexpr uint32_t CONNECTION_TIMEOUT_ID = 0;
static constexpr uint32_t OPERATION_TIMEOUT_ID = 1;
static constexpr uint32_t CONNECT_TIMEOUT_MS = 45000;
static constexpr uint32_t OPERATION_TIMEOUT_MS = 30000;
static constexpr int GATT_BUSY = 0x84;
static constexpr int HCI_CONNECTION_TIMEOUT = 0x08;
static constexpr size_t MAX_ATTRIBUTE_LENGTH = 512;

static bool parse_uuid(JsonVariant value, ble_device_base::ESPBTUUID &uuid) {
  if (!value.is<const char *>())
    return false;
  const JsonString text = value.as<JsonString>();
  if (text.size() != 4 && text.size() != 8 && text.size() != 36)
    return false;
  for (size_t index = 0; index < text.size(); index++) {
    if (text.size() == 36 && (index == 8 || index == 13 || index == 18 || index == 23)) {
      if (text.c_str()[index] != '-')
        return false;
    } else if (parse_hex_char(text.c_str()[index]) == INVALID_HEX_CHAR) {
      return false;
    }
  }
  uuid = ble_device_base::ESPBTUUID::from_raw(text.c_str(), text.size());
  return true;
}

static bool parse_handle(JsonVariant value, uint16_t &handle) {
  if (!value.is<uint16_t>() || value.as<uint16_t>() == 0)
    return false;
  handle = value.as<uint16_t>();
  return true;
}

static bool parse_data(JsonVariant value, std::array<uint8_t, MAX_ATTRIBUTE_LENGTH> &data, uint16_t &length) {
  if (!value.is<const char *>())
    return false;
  const JsonString text = value.as<JsonString>();
  if (text.size() > data.size() * 2 || text.size() % 2 != 0)
    return false;
  length = text.size() / 2;
  return parse_hex(text.c_str(), text.size(), data.data(), length) == text.size();
}

void HostGattClient::setup() {
  this->slot_ = this->parent_->register_client(this);
  if (this->slot_ == 0xFF)
    this->mark_failed(LOG_STR("No host Bluetooth connection slot"));
}

void HostGattClient::dump_config() { ESP_LOGCONFIG(TAG, "Host Bluetooth GATT client, slot %u", this->slot_); }

void HostGattClient::prepare_command_(JsonDocument &command, const char *operation) {
  command["op"] = operation;
  command["slot"] = this->slot_;
  command["generation"] = this->generation_;
}

int HostGattClient::connect(uint64_t address, uint8_t addr_type) {
  if (this->slot_ == 0xFF)
    return GATT_ERR_NOT_CONNECTED;
  if (this->state_ != State::STATE_IDLE)
    return GATT_BUSY;
  if (address > 0xFFFFFFFFFFFFULL)
    return 0x12;
  this->generation_++;
  this->release_services();
  char address_text[13];
  std::snprintf(address_text, sizeof(address_text), "%012" PRIX64, address);
  JsonDocument command;
  this->prepare_command_(command, "connect");
  command["address"] = address_text;
  command["addr_type"] = addr_type;
  if (!this->parent_->send_command(command))
    return GATT_ERR_NOT_CONNECTED;
  this->state_ = State::STATE_CONNECTING;
  this->disconnect_reason_ = 0;
  this->set_timeout(CONNECTION_TIMEOUT_ID, CONNECT_TIMEOUT_MS,
                    [this]() { this->begin_disconnect_(HCI_CONNECTION_TIMEOUT, ETIMEDOUT); });
  return 0;
}

int HostGattClient::gatt_disconnect() {
  if (this->state_ == State::STATE_IDLE)
    return GATT_ERR_NOT_CONNECTED;
  if (this->state_ != State::STATE_DISCONNECTING)
    this->begin_disconnect_(0, GATT_ERR_NOT_CONNECTED);
  return 0;
}

void HostGattClient::begin_disconnect_(int reason, int operation_error) {
  this->state_ = State::STATE_DISCONNECTING;
  this->disconnect_reason_ = reason;
  JsonDocument command;
  this->prepare_command_(command, "disconnect");
  const bool sent = this->parent_->send_command(command);
  this->set_timeout(CONNECTION_TIMEOUT_ID, sent ? ble_device_base::GATT_DISCONNECT_TIMEOUT_MS : 0, [this]() {
    this->finish_connection_(this->disconnect_reason_ != 0 ? this->disconnect_reason_ : HCI_CONNECTION_TIMEOUT);
  });
  this->fail_operation_(operation_error);
}

void HostGattClient::finish_connection_(int error) {
  const bool was_connecting = this->state_ == State::STATE_CONNECTING;
  this->state_ = State::STATE_DISCONNECTING;
  this->cancel_timeout(CONNECTION_TIMEOUT_ID);
  this->fail_operation_(error != 0 ? error : GATT_ERR_NOT_CONNECTED);
  this->release_services();
  this->state_ = State::STATE_IDLE;
  if (was_connecting && error == 0x3E)
    this->listener_->on_link_open(false);
  this->listener_->on_connection_state(false, 0, error);
}

void HostGattClient::on_bridge_lost() {
  if (this->state_ != State::STATE_IDLE)
    this->finish_connection_(GATT_ERR_NOT_CONNECTED);
}

int HostGattClient::send_operation_(JsonDocument &command, Operation operation, uint16_t handle) {
  if (this->state_ != State::STATE_CONNECTED)
    return GATT_ERR_NOT_CONNECTED;
  if (this->operation_ != Operation::OPERATION_NONE)
    return GATT_BUSY;
  if (operation != Operation::OPERATION_SERVICES && handle == 0)
    return 0x01;
  command["handle"] = handle;
  if (!this->parent_->send_command(command))
    return GATT_ERR_NOT_CONNECTED;
  this->operation_ = operation;
  this->operation_handle_ = handle;
  this->set_timeout(OPERATION_TIMEOUT_ID, OPERATION_TIMEOUT_MS,
                    [this]() { this->begin_disconnect_(HCI_CONNECTION_TIMEOUT, ETIMEDOUT); });
  return 0;
}

int HostGattClient::discover_services() {
  JsonDocument command;
  this->prepare_command_(command, "services");
  const int result = this->send_operation_(command, Operation::OPERATION_SERVICES, 0);
  if (result == 0)
    this->release_services();
  return result;
}

int HostGattClient::read_characteristic(uint16_t handle) {
  JsonDocument command;
  this->prepare_command_(command, "read_characteristic");
  return this->send_operation_(command, Operation::OPERATION_READ, handle);
}

int HostGattClient::read_descriptor(uint16_t handle) {
  JsonDocument command;
  this->prepare_command_(command, "read_descriptor");
  return this->send_operation_(command, Operation::OPERATION_READ, handle);
}

int HostGattClient::write_(const char *operation, uint16_t handle, const uint8_t *data, uint16_t len, bool response) {
  if (len > MAX_ATTRIBUTE_LENGTH || (len != 0 && data == nullptr))
    return 0x0D;
  char encoded[MAX_ATTRIBUTE_LENGTH * 2 + 1];
  format_hex_to(encoded, sizeof(encoded), data, len);
  JsonDocument command;
  this->prepare_command_(command, operation);
  command["data"] = encoded;
  command["response"] = response;
  return this->send_operation_(command, Operation::OPERATION_WRITE, handle);
}

int HostGattClient::write_characteristic(uint16_t handle, const uint8_t *data, uint16_t len, bool response) {
  return this->write_("write_characteristic", handle, data, len, response);
}

int HostGattClient::write_descriptor(uint16_t handle, const uint8_t *data, uint16_t len) {
  return this->write_("write_descriptor", handle, data, len, true);
}

int HostGattClient::notify_characteristic(uint16_t handle, bool enable) {
  JsonDocument command;
  this->prepare_command_(command, "notify");
  command["enable"] = enable;
  const int result = this->send_operation_(command, Operation::OPERATION_NOTIFY, handle);
  if (result == 0)
    this->notify_enable_ = enable;
  return result;
}

void HostGattClient::fail_operation_(int error) {
  const Operation operation = this->operation_;
  const uint16_t handle = this->operation_handle_;
  this->operation_ = Operation::OPERATION_NONE;
  this->cancel_timeout(OPERATION_TIMEOUT_ID);
  switch (operation) {
    case Operation::OPERATION_NONE:
      break;
    case Operation::OPERATION_SERVICES:
      this->release_services();
      this->listener_->on_service_discovery_done(error);
      break;
    case Operation::OPERATION_READ:
      this->listener_->on_read_result(handle, nullptr, 0, error);
      break;
    case Operation::OPERATION_WRITE:
      this->listener_->on_write_result(handle, error);
      break;
    case Operation::OPERATION_NOTIFY:
      this->listener_->on_notify_state(handle, this->notify_enable_, error);
      break;
  }
}

ble_device_base::GattServiceTable HostGattClient::get_service_table() {
  return {this->services_.data(),
          this->characteristics_.data(),
          this->descriptors_.data(),
          static_cast<uint16_t>(this->services_.size()),
          static_cast<uint16_t>(this->characteristics_.size()),
          static_cast<uint16_t>(this->descriptors_.size())};
}

void HostGattClient::release_services() {
  std::vector<ble_device_base::GattService>().swap(this->services_);
  std::vector<ble_device_base::GattCharacteristic>().swap(this->characteristics_);
  std::vector<ble_device_base::GattDescriptor>().swap(this->descriptors_);
}

bool HostGattClient::parse_services_(JsonVariant value) {
  static constexpr size_t MAX_TABLE_SIZE = std::numeric_limits<uint16_t>::max();
  if (!value.is<JsonArray>() || value.size() > MAX_TABLE_SIZE)
    return false;
  for (JsonVariant service_value : value.as<JsonArray>()) {
    if (!service_value.is<JsonObject>())
      return false;
    ble_device_base::GattService service{};
    if (!parse_uuid(service_value["uuid"], service.uuid) ||
        !parse_handle(service_value["handle"], service.start_handle) ||
        !service_value["characteristics"].is<JsonArray>())
      return false;
    JsonArray characteristics = service_value["characteristics"].as<JsonArray>();
    if (characteristics.size() > MAX_TABLE_SIZE - this->characteristics_.size())
      return false;
    service.end_handle = service.start_handle;
    service.first_characteristic = this->characteristics_.size();
    service.characteristic_count = characteristics.size();
    for (JsonVariant characteristic_value : characteristics) {
      if (!characteristic_value.is<JsonObject>())
        return false;
      ble_device_base::GattCharacteristic characteristic{};
      if (!parse_uuid(characteristic_value["uuid"], characteristic.uuid) ||
          !parse_handle(characteristic_value["handle"], characteristic.value_handle) ||
          !characteristic_value["properties"].is<uint8_t>() || !characteristic_value["descriptors"].is<JsonArray>())
        return false;
      JsonArray descriptors = characteristic_value["descriptors"].as<JsonArray>();
      if (descriptors.size() > MAX_TABLE_SIZE - this->descriptors_.size())
        return false;
      characteristic.end_handle = characteristic.value_handle;
      characteristic.properties = characteristic_value["properties"].as<uint8_t>();
      characteristic.first_descriptor = this->descriptors_.size();
      characteristic.descriptor_count = descriptors.size();
      for (JsonVariant descriptor_value : descriptors) {
        if (!descriptor_value.is<JsonObject>())
          return false;
        ble_device_base::GattDescriptor descriptor{};
        if (!parse_uuid(descriptor_value["uuid"], descriptor.uuid) ||
            !parse_handle(descriptor_value["handle"], descriptor.handle))
          return false;
        characteristic.end_handle = std::max(characteristic.end_handle, descriptor.handle);
        this->descriptors_.push_back(descriptor);
      }
      service.end_handle = std::max(service.end_handle, characteristic.end_handle);
      this->characteristics_.push_back(characteristic);
    }
    this->services_.push_back(service);
  }
  return true;
}

void HostGattClient::on_bridge_event(JsonObject event) {
  if (!event["slot"].is<uint8_t>() || event["slot"].as<uint8_t>() != this->slot_ ||
      !event["generation"].is<uint32_t>() || event["generation"].as<uint32_t>() != this->generation_ ||
      !event["event"].is<const char *>() || this->state_ == State::STATE_IDLE)
    return;
  const char *type = event["event"].as<const char *>();
  if (std::strcmp(type, "connection") == 0) {
    if (!event["connected"].is<bool>() || !event["error"].is<int>())
      return;
    const int error = event["error"].as<int>();
    if (!event["connected"].as<bool>()) {
      this->finish_connection_(error != 0 ? error : this->disconnect_reason_);
    } else if (this->state_ == State::STATE_CONNECTING && error == 0 && event["mtu"].is<uint16_t>() &&
               event["mtu"].as<uint16_t>() >= ble_device_base::DEFAULT_ATT_MTU && event["mtu"].as<uint16_t>() <= 517) {
      this->cancel_timeout(CONNECTION_TIMEOUT_ID);
      this->state_ = State::STATE_CONNECTED;
      this->listener_->on_link_open(true);
      this->listener_->on_connection_state(true, event["mtu"].as<uint16_t>(), 0);
    }
    return;
  }
  if (this->state_ != State::STATE_CONNECTED)
    return;
  if (std::strcmp(type, "services") == 0 && this->operation_ == Operation::OPERATION_SERVICES) {
    if (!event["error"].is<int>())
      return;
    int error = event["error"].as<int>();
    if (error == 0 && !this->parse_services_(event["services"])) {
      ESP_LOGW(TAG, "[%u] Invalid service database from Bluetooth helper", this->slot_);
      error = GATT_ERR_UNLIKELY;
    }
    if (error != 0) {
      this->fail_operation_(error);
    } else {
      this->operation_ = Operation::OPERATION_NONE;
      this->cancel_timeout(OPERATION_TIMEOUT_ID);
      this->listener_->on_service_discovery_done(0);
    }
    return;
  }
  uint16_t handle;
  if (!parse_handle(event["handle"], handle))
    return;
  if (std::strcmp(type, "notification") == 0) {
    std::array<uint8_t, MAX_ATTRIBUTE_LENGTH> data;
    uint16_t length;
    if (parse_data(event["data"], data, length))
      this->listener_->on_notify_data(handle, data.data(), length);
    return;
  }
  if (handle != this->operation_handle_ || !event["error"].is<int>())
    return;
  int error = event["error"].as<int>();
  if (std::strcmp(type, "read") == 0 && this->operation_ == Operation::OPERATION_READ) {
    std::array<uint8_t, MAX_ATTRIBUTE_LENGTH> data;
    uint16_t length = 0;
    if (error == 0 && !parse_data(event["data"], data, length))
      error = GATT_ERR_UNLIKELY;
    this->operation_ = Operation::OPERATION_NONE;
    this->cancel_timeout(OPERATION_TIMEOUT_ID);
    this->listener_->on_read_result(handle, error == 0 ? data.data() : nullptr, error == 0 ? length : 0, error);
  } else if (std::strcmp(type, "write") == 0 && this->operation_ == Operation::OPERATION_WRITE) {
    this->operation_ = Operation::OPERATION_NONE;
    this->cancel_timeout(OPERATION_TIMEOUT_ID);
    this->listener_->on_write_result(handle, error);
  } else if (std::strcmp(type, "notify") == 0 && this->operation_ == Operation::OPERATION_NOTIFY) {
    if (error == 0 && (!event["enabled"].is<bool>() || event["enabled"].as<bool>() != this->notify_enable_))
      error = GATT_ERR_UNLIKELY;
    this->operation_ = Operation::OPERATION_NONE;
    this->cancel_timeout(OPERATION_TIMEOUT_ID);
    this->listener_->on_notify_state(handle, this->notify_enable_, error);
  }
}

}  // namespace esphome::bluetooth_connection

#endif
