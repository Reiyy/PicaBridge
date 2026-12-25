# 配置修改

本项目的所有配置都在config,json中完成
本节将说明如何配置config.json，以及其中各项参数的含义

## 初始化标志
**不应修改**
```json
"is_init": false,
```
该参数用于标记当前哔咔桥安装是否已完成初始化。应由程序自动管理，不建议手动修改。

## 监听地址
**必填项**
```json
"Listen": "0.0.0.0:7777",
```
该参数用于指定Flask的监听地址和端口，默认为7777，  
如果你希望从源代码运行并需要修改默认监听端口，可在此修改。  
如果你使用Docker运行，可以直接修改Docker映射端口，但如果你想使用host网络模式，也可在此修改。

## PicaBridge URL
**必填项**
```json
"PicaBridge_URL": "https://picaapi.example.com:2333",
```
用于设置PicaBridge的URL，APP通过此URL访问哔咔桥  
注意：url后面不要添加`/`

## JWT Token密钥
**必填项**
```json
"JWT_KEY": "efvsp8iwo4tn0bh9a83rs45u8bqhy939",
```
随机字符串，生成及验证JWT Token时需要使用此密钥

## LANraragi API
**必填项**
```json
"lrr_Api": "https://lrr.example.com:2333",
"lrr_Api_Key": "CQk0yXHxivXo7IlPuSQ74S2TETM8XIWj",
```
填写LANraragi的URL及API密钥

## ~~头像上传路径~~
**！！已弃用的配置！！**
```json
"avatarfilepath": "/data/wwwroot/picabridge/assets/img/avatar",
```
~~ 用户上传头像的保存路径，如果你不需要头像，可不填。~~ 

## 数据库配置
**必填项**
```json
"db": {
    "host": "192.168.7.42",
    "user": "picabridge",
    "password": "picabridge",
    "name": "picabridge",
    "pool": {
        "maxconnections": 10,
        "mincached": 2,
        "blocking": true,
        "ping": 7,
        "reset": true
    }
}
```
请填写你的数据库连接信息，并根据你的需要设置数据库连接池参数

## 系统配置
**必填项**
```json
"SysConfig": {
    "Debug": false,
    "AllowRegister": true,
    "TrustProxy": false,
    "UpdateChannel": "stable"
},
```
Debug：控制Debug日志输出，默认为false  
AllowRegister：是否允许新用户注册，默认为true  
TrustProxy：是否信任反向代理头，默认为false  
UpdateChannel：更新检测通道，可选 `"stable"`（仅正式版）或 `"beta"`（接收测试版与正式版），默认为 `"stable"`

## URL映射
**必填项**
```json
"URL_Mappings": {
    "lrr_img": "https://lrr.example.com:2333",
    "assets": "https://picaapi.example.com:2333",
    "img": "https://cdn.example.com"
}
```
**`lrr_img`和`assets`由Web配置自动管理，同步使用`lrr_Api`和`PicaBridge_URL`的配置，不能删除，不建议手动修改。**

**如果你选择使用哔咔桥提供的diy端点来提供静态资源，此处配置可不理会。**

由于哔咔APP在加载图片资源时，会在路径中固定加入`/static/`，需要让所有资源指向哔咔桥，然后由Flask通过302跳转到实际URL。  
还需要通过URL映射规则来指定302跳转目的地。  
哔咔桥默认通过`PicaBridge_URL`指定的URL前缀访问资源。  
在配置公告，分类的`thumb`参数时，不需要加域名，仅填写后面的URL路径即可。

以下是例子：  
假设某图片资源的实际URL是：`https://cdn.example.com/img/2025/03/03/4ca579d5a93ca.jpg`  
需要取该渠道资源url中固定不变的部分，比如这是我的图床资源，其固定以`img`开头。  
那么设置映射规则`"img": "https://cdn.example.com"`  
调用该资源的`thumb`参数为`img/2025/03/03/4ca579d5a93ca.jpg`  
`PicaBridge_URL`为`https://picaapi.example.com:2333`  

效果：  
客户端访问`https://picaapi.example.com:2333/static/img/2025/03/03/4ca579d5a93ca.jpg`  
Flask根据映射规则`"img": "https://cdn.example.com"`，  
302跳转到实际URL：`https://cdn.example.com/img/2025/03/03/4ca579d5a93ca.jpg`  

以下是我的配置例子：
```json
"URL_Mappings": {
    "lrr_img": "https://bzlib.home.example.com:2333",
    "assets": "https://picaapi.example.com:2333",
    "img": "https://cdn.example.com"
},
```
lrr_img是lanraragi资源用。  
assets是哔咔桥配套nginx服务器上的资源，比如用户头像等。  
img是我的cdn地址，因为我在announcements中公告使用的图片资源来自我的cdn。  
这里面lrr_img和assets是必须的，img根据你自己的情况而定，你也可以把图片资源都放到nginx上，统一使用assets规则。

## 救哔咔告图片资源
```json
"AD_Help_Pica": {
    "image": "assets/img/ezgif-1-83147a2658.gif"
},
```
用于设置客户端中`点击救哔咔`的图片资源，在MyPica App中被指定为跳转到LRR网页。

## ~~APP版本更新信息~~  
**！！已弃用的配置！！**
```json
"initPlatform": {
    "imageServer": "https://picaapi.example.com:2333/static/",
    "latestApplication": {
        "_id": "3ed58b151e103c60e7663b19",
        "downloadUrl": "https://picaapi.example.com:2333/assets/app_updates/2.7.0.1.2.2-398-lspatched_sign.apk",
        "updateContent": "【一般更新】",
        "version": "2.2.1.3.3.4",
        "updated_at": "2025-03-10T01:39:07.363Z",
        "created_at": "2025-03-10T01:39:07.363Z",
        "apk": {
            "originalName": "2.7.0.1.2.2-398-lspatched_sign.apk",
            "path": "assets/app_updates/2.7.0.1.2.2-398-lspatched_sign.apk",
            "fileServer": "https://picaapi.example.com:2333"
        }
    }
},
```
~~用于设置更新信息，如果你使用MyPica App，~~  
~~请把你使用的MyPica App版本号填入到"version"中。~~
~~保持版本号一致则不会弹出更新窗口。~~  
~~从github发布动态获取版本信息的功能正在规划中）~~
已完成从github发布自动获取的功能。

## 分类配置
```json
"categories": {
    "分类一": {
        "lrr_id": "lanraragi的分类ID，比如：SET_1727680889",
        "rule": [0,"语言:汉语","language:中国翻訳"],
        "id": "5821859b5f6b9a4f93d12345",
        "title": "分类一",
        "description": "分类一简介",
        "thumb": "assets/img/categories/shurou.png"
    },
    "分类2": {
        "lrr_id": "SET_1728329300",
        "rule": [0,"语言:日语","语言:英语"],
        "id": "5821859b5f6b9a4f93d12347",
        "title": "生肉",
        "description": "生肉，指代未翻译的作品",
        "thumb": "assets/img/categories/shurou.png"
    }
},
"SFW_categories": {
    "SFW分类一": {
        "lrr_id": "SET_1728329318",
        "rule": [1,"重新分类:无H"],
        "id": "583ac59b5f7n456f7uyt6789",
        "title": "SFW分类一",
        "description": "SFW分类一",
        "thumb": "assets/img/categories/default.png"
    }
}
```
分类配置，你可以在此处设置在哔咔APP内显示的分类。  
由于哔咔桥支持`SFW/NSFW`模式切换，  
categories`指定`NSFW`模式下的分类，`SFW_categories`指定`SFW`模式下的分类。  

此处设置的分类必须存在于LANraragi中，当你点击分类后，会通过`lrr_id`获取分类中的漫画。  
具体的分类配置请查看LANraragi文档。

参数`lrr_id`指定LANraragi中的分类ID  
参数`rule`指定分类规则，如果你使用LANraragi的动态分类，需设置成一致的规则，目前只支持标签规则。  
`[0,"语言:日语","语言:英语"]`，中第一个参数指定完全匹配或部分匹配，`0`为部分匹配，`1`为完全匹配。

~~于LANraragi API性能的问题，哔咔桥返回的漫画元数据是从自身的数据库中读取，需要使用`/initcmc`命令定期同步LANraragi元数据。~~ (已完成自动同步功能)  
由于LANraragi API的问题，当使用动态分类时，无法通过API获取相应漫画的分类，只能获取分类下的所有漫画。  
因此在同步数据时，必须额外指定和动态分类一致的匹配规则来为漫画附加分类。

参数`id`为哔咔中分类的id，可随意设置  
`title` 分类的名称  
`description` 分类的简介  
`thumb` 分类图片

## 公告配置
```json
"announcements": {
    "公告1": {
        "id": "66eeec47c765ef0843f44812",
        "title": "欢迎来到 哔咔桥PicaBridge",
        "content": "领养一只属于你的哔咔娘吧！",
        "thumb": "img/2024/10/08/48d9b9a733185.png"
    },
    "公告2": {
        "id": "78eeec47c765ef0843f44964",
        "title": "PicaBridge Wiki🦉",
        "content": "PicaBridge 说明\n命令：\n命令通过发表评论的方式执行。\n分为全局命令和普通命令，全局命令只能在首页留言板中执行。\n普通命令可以在漫画评论区内执行。在哪本漫画的评论区执行，则该命令操作的就是哪本漫画。\n\n命令列表：\n1.切换模式命令\n用法：\n/模式切换 <sfw/nsfw>\n/modesw <sfw/nsfw>\n\n更多命令待补充。",
        "thumb": "img/2025/03/08/9a9b968b95b74.png"
    }
},
"banners": {
    "横幅公告1": {
        "id": "toBe1",
        "title": "Open Lanraragi",
        "shortDescription": "PicaBridge",
        "type": "web",
        "link": "https://lrr.example.com:2333/",
        "thumb": "img/2022/08/31/b44125355d4c5.png"
    }
},
```

## 常用关键字
```json
"keywords": {
    "NSFW": ["熟肉","生肉","长篇","短篇","单行本"],
    "SFW": ["无H"]
    }
```
用于设置`绅士都在搜的关键字`。  
在MyPica App中为常用标签。

## 动态启动图
```json
"LaunchImage": {
    "GeneralDay": {
        "1": ["https://cdn.example.com/img/2025/02/13/763053dc0dd86.jpg","https://cdn.example.com/img/2025/02/14/fbf645c7b500b.jpg"],
        "2": ["https://cdn.example.com/img/2025/03/03/4ca579d5a93ca.jpg","https://cdn.example.com/img/2025/03/03/50f4c1e57d89a.jpg"]
    },
    "NSFW": {
        "n1": ["https://cdn.example.com/img/2025/03/03/6b83f9e75762d.jpg","https://cdn.example.com/img/2025/03/03/f2d3700ab7a6b.jpg"],
        "n2": ["https://cdn.example.com/img/2025/03/03/924f1a78c6e84.jpg","https://cdn.example.com/img/2025/03/03/e78666e4f4be7.jpg"]
    },
    "SpeciallDay": {
        "烧烤节": ["0215","https://cdn.example.com/img/2025/02/13/4954cb7d59db7.jpg","https://cdn.example.com/img/2025/02/13/4954cb7d59db7.jpg"]
    }
},
```
哔咔桥额外实现了动态启动图功能，需配合MyPica App使用。

**注意：App启动时会下载图片到本地缓存，下次启动App时生效。**

## 常用关键字
```json
"FilterKeywords": {
    "1": ["设定集", "设定集", "设\n定\n集"],
    "2": ["生肉", "生肉", "生\n肉"],
    "3": ["AI生成", "AI生成", "AI\n生\n成"],
    "4": ["百合", "百合"],
    "5": ["重口", "重口"],
    "6": ["无H", "无H"],
    "7": ["CG", "CG"],
    "8": ["同人志", "同人志"]

}
```
和“可自定义的分类屏蔽项”功能配合使用，漫画列表上方有八个屏蔽按钮，此处的配置可以自定义这些按钮所对应的分类。  
ID 1-8 按顺序从左到右对应顶部的八个按钮。  
前三个按钮还对应在漫画右侧出现的特殊高亮标签。  

数组中的元素代表的含义如下：  
第一个：屏蔽按钮上的显示文本
第二个：代码逻辑实际屏蔽的分类文本
第三个：（只针对前三个按钮）为特殊高亮标签的显示文本，需要加"\n"换行符来竖向显示。

例如：  
你设置"2": ["生肉", "未翻译", "生\n肉"],  
那么显示在UI界面的按钮上的文本就是“生肉”，  
你点击按钮启用屏蔽，实际屏蔽的是分类名为“未翻译”的分类中的漫画，  
漫画右侧的特殊高亮标签显示的则是竖向的“生肉”文本。

前两项也可以设置成一样的，根据你的实际情况配置。

**注意：此处配置完成后，重启App一次，此时会下载配置到本地保存，再次重启App应用配置。**
