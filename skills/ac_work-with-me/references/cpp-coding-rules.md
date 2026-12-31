# C++ AI 编程规则

本文档规定 AI 在编写、修改、重构或审查 C++ 代码时应遵循的编码习惯、设计原则和实现规范。

## 类设计与数据封装

### 私有数据类设计（Pimpl）

采用类似 Qt 的私有数据类设计模式（Pimpl），将类的接口与内部数据分离，隐藏实现细节，减少头文件依赖。

#### 适用范围

- 默认使用：具有内部状态的业务类、管理类、控制类、窗口类及自定义控件等。
- 不强制使用：纯接口类、纯静态工具类、简单值类型、纯数据结构体及私有数据类自身等。

#### 编写规范

- 命名与声明：私有数据类统一命名为 `类名_private`，在主类头文件中、主类声明之前进行前置声明。
- 定义位置：在对应源文件顶部、头文件引用之后、主类成员函数实现之前完整定义私有数据类，不单独为其创建头文件。
- 数据管理：将主类的私有成员数据及内部状态集中存放在私有数据类中。主类使用 `std::unique_ptr` 独占该实例，指针统一命名为 `d_ptr`，通过 `d_ptr->` 访问数据和辅助函数。
- 生命周期：在主类构造函数的初始化列表中使用 `std::make_unique` 创建实例。在头文件中声明主类析构函数，在源文件中私有数据类定义之后实现析构函数，确保销毁实例时类型完整。
- 职责划分：私有数据类可以包含与自身数据直接相关的初始化、重置、校验及状态管理等辅助函数。主类负责对外接口、核心业务逻辑和业务流程控制。

#### 标准代码示例：设备管理类

以下示例使用 C++14 及以上版本，展示私有数据的声明、创建、访问及重置。

##### DeviceManager.h

```cpp
#pragma once

#include <memory>

// 设备管理类的私有数据类型，完整定义位于源文件中。
class DeviceManager_private;

/**
 * @brief 管理设备及其连接状态。
 */
class DeviceManager
{
public:
    /**
     * @brief 创建设备管理器，初始状态为未连接。
     */
    DeviceManager();

    /**
     * @brief 销毁设备管理器并释放私有数据。
     */
    ~DeviceManager();

    /**
     * @brief 查询设备连接状态。
     * @return 已连接返回 true，否则返回 false。
     */
    bool isConnected() const;

    /**
     * @brief 清除设备编号，将连接状态恢复为未连接。
     */
    void reset();

private:
    std::unique_ptr<DeviceManager_private> d_ptr;  ///< 独占管理设备的私有数据
};
```

##### DeviceManager.cpp

```cpp
#include "DeviceManager.h"

/**
 * @brief 集中管理设备编号及连接状态。
 */
class DeviceManager_private
{
public:
    /**
     * @brief 将设备数据恢复至初始状态。
     */
    void reset()
    {
        deviceId    = -1;
        isConnected = false;
    }

public:
    int  deviceId    = -1;     ///< 设备编号，-1 表示无效设备
    bool isConnected = false;  ///< 设备连接状态
};

DeviceManager::DeviceManager()
    : d_ptr(std::make_unique<DeviceManager_private>())
{
}

DeviceManager::~DeviceManager() = default;

bool DeviceManager::isConnected() const
{
    return d_ptr->isConnected;
}

void DeviceManager::reset()
{
    d_ptr->reset();
}
```
