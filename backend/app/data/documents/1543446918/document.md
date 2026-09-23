# **已了解的内容**

这是前言部分

## 1.1 [**Kubernetes**](https://kubernetes.p2hp.com/docs/concepts/overview/)**部分**

1. 了解部署应用时的负载均衡；
2. 了解部署应用的数据挂载方式（StorageClass）；
3. 了解应用的调度方式；
4. 了解应用的网络访问和DNS解析方式；
5. 了解应用的健康检查和生命周期管理；
6. 了解如何部署有状态和无状态应用；

<table><tr><td><ol><li>了解部署应用时的负载均衡；</li></ol></td><td><ol><li>了解部署应用时的负载均衡；</li></ol></td></tr><tr><td><ol><li>了解部署应用的数据挂载方式（StorageClass）；</li></ol></td><td><ol><li>了解部署应用的数据挂载方式（StorageClass）；</li></ol></td></tr><tr><td><ol><li>了解应用的调度方式；</li></ol></td><td><ol><li>了解应用的调度方式；</li></ol></td></tr><tr><td><ol><li>了解应用的网络访问和DNS解析方式；</li></ol></td><td><ol><li>了解应用的网络访问和DNS解析方式；</li></ol></td></tr><tr><td><ol><li>了解应用的健康检查和生命周期管理；</li></ol></td><td><ol><li>了解应用的健康检查和生命周期管理；</li></ol></td></tr><tr><td><ol><li>了解如何部署有状态和无状态应用；</li></ol></td><td><ol><li>了解如何部署有状态和无状态应用；</li></ol></td></tr></table>
  
表一 k8s部分

## 1.2 **kubeedge部分**

1. 了解边云应用双向访问方式；
2. 了解Edge端断网时的边缘自治能力；
3. 了解Edge应用的边边协同方式；
4. 实现Edge端部署mapper实例，采集本地数据，本地进行数据处理后推送到云端；

![](images/ad42aeb55ec2958285a27bc0ed57401271cbcd216795dcd40c5f4c2e865eeee5.jpg)  
图一 呵呵

# **已了解的内容**

## 1.3 **Sedna部分**

实现边端和云端联合推理：

实现方式：

- Edge端使用vllm部署小模型，云端使用vllm部署另一个小模型；
- 根据小模型输出内容，检测其Token置信度和困惑度；
- 通过实现Sedna的难例挖掘算法，判断小模型有没有产生“幻觉”；
- 出现“幻觉”时，自动调用云端大模型做出本次回复。

## 1.4 **模型部署**

1. 了解vllm使用GPU部署模型的方式；
2. 了解vllm部署embedding模型的方式；

## 1.5 **模型训练**

1. 了解如何进行预训练；
2. 了解如何进行增量训练；

## **6.Agent后端部分**

了解FastAPI的：

- 网络通信；
- 多租户认证；
- 跨域处理；
- 数据校验；
- SwaggerUI；

## **7.Agent前端部分**

1. 部署Open Web UI，并接入vllm本地模型；
2. 实现大模型联网搜索功能；

# **本月计划**

## **8.正在熟悉的内容**

1. 了解Milvus云原生向量数据库的使用方式；
2. 了解使用Open Web UI部署企业级RAG数据库的方式；
3. 了解FastMCP最新功能；