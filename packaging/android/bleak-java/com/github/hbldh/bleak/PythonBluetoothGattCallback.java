package com.github.hbldh.bleak;

import java.net.ConnectException;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ExecutionException;
import java.util.HashMap;
import java.util.UUID;

import android.bluetooth.BluetoothGatt;
import android.bluetooth.BluetoothGattCallback;
import android.bluetooth.BluetoothGattCharacteristic;
import android.bluetooth.BluetoothGattDescriptor;
import android.bluetooth.BluetoothProfile;


public final class PythonBluetoothGattCallback extends BluetoothGattCallback
{
    public interface Interface
    {
        public void onConnectionStateChange(int status, int newState);
        public void onMtuChanged(int mtu, int status);
        public void onServicesDiscovered(int status);
        public void onCharacteristicChanged(int handle, byte[] value);
        public void onCharacteristicRead(int handle, int status, byte[] value);
        public void onCharacteristicWrite(int handle, int status);
        public void onDescriptorRead(String uuid, int status, byte[] value);
        public void onDescriptorWrite(String uuid, int status);
    }
    private Interface callback;

    public PythonBluetoothGattCallback(Interface pythonCallback)
    {
        callback = pythonCallback;
    }

    @Override
    public void onConnectionStateChange(BluetoothGatt gatt, int status, int newState)
    {
        callback.onConnectionStateChange(status, newState);
    }

    @Override
    public void onMtuChanged(BluetoothGatt gatt, int mtu, int status)
    {
        callback.onMtuChanged(mtu, status);
    }

    @Override
    public void onServicesDiscovered(BluetoothGatt gatt, int status)
    {
        callback.onServicesDiscovered(status);
    }

    @Override
    public void onCharacteristicRead(BluetoothGatt gatt, BluetoothGattCharacteristic characteristic, int status)
    {
        byte[] value = characteristic.getValue();
        if (value == null) {
            value = new byte[0];
        }
        callback.onCharacteristicRead(characteristic.getInstanceId(), status, value);
    }

    @Override
    public void onCharacteristicRead(BluetoothGatt gatt, BluetoothGattCharacteristic characteristic, byte[] value, int status)
    {
        if (value == null) {
            value = characteristic.getValue();
        }
        if (value == null) {
            value = new byte[0];
        }
        callback.onCharacteristicRead(characteristic.getInstanceId(), status, value);
    }

    @Override
    public void onCharacteristicWrite(BluetoothGatt gatt, BluetoothGattCharacteristic characteristic, int status)
    {
        callback.onCharacteristicWrite(characteristic.getInstanceId(), status);
    }

    @Override
    public void onCharacteristicChanged(BluetoothGatt gatt, BluetoothGattCharacteristic characteristic)
    {
        byte[] value = characteristic.getValue();
        if (value == null) {
            value = new byte[0];
        }
        callback.onCharacteristicChanged(characteristic.getInstanceId(), value);
    }

    // Android 13+ (API 33). The framework calls this overload; the 2-arg
    // default may see a null getValue(). Forward the provided bytes.
    @Override
    public void onCharacteristicChanged(BluetoothGatt gatt, BluetoothGattCharacteristic characteristic, byte[] value)
    {
        if (value == null) {
            value = characteristic.getValue();
        }
        if (value == null) {
            value = new byte[0];
        }
        callback.onCharacteristicChanged(characteristic.getInstanceId(), value);
    }

    @Override
    public void onDescriptorRead(BluetoothGatt gatt, BluetoothGattDescriptor descriptor, int status)
    {
        callback.onDescriptorRead(descriptor.getUuid().toString(), status, descriptor.getValue());
    }

    @Override
    public void onDescriptorWrite(BluetoothGatt gatt, BluetoothGattDescriptor descriptor, int status)
    {
        callback.onDescriptorWrite(descriptor.getUuid().toString(), status);
    }
}
