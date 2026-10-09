<mxfile host="Electron" agent="Mozilla/5.0">
  <diagram id="maritime_c2_arch_left_center_right" name="边海指控与AI协同作战(左中右布局)">
    <mxGraphModel dx="3458" dy="1958" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="0" pageScale="1" pageWidth="2560" pageHeight="1780" background="#FFFFFF" math="0" shadow="0">
      <root>
        <mxCell id="0" />
        <mxCell id="1" parent="0" />
        <mxCell id="AGT" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#F9F4FB;strokeColor=#8E44AD;strokeWidth=2.5;fontColor=#512E5F;fontSize=14;fontStyle=1;align=center;verticalAlign=top;spacingTop=12;arcSize=4;" value="&lt;font style=&quot;font-size: 22px;&quot;&gt;AI 智能体系统 &lt;/font&gt;" vertex="1">
          <mxGeometry height="2730" width="1220" x="-530" y="-670" as="geometry" />
        </mxCell>
        <mxCell id="AGT_CORE" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#F5EEF8;strokeColor=#6C3483;strokeWidth=2;fontColor=#512E5F;fontSize=13;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;dashed=1;" value=" " vertex="1">
          <mxGeometry height="1337" width="1120" x="-490" y="-570" as="geometry" />
        </mxCell>
        <mxCell id="AGT_SUPERVISOR" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="主控智能体 Supervisor&lt;br&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; color: rgb(27, 27, 30); font-family: Inter, sans-serif; text-align: start; background-color: rgb(245, 245, 245);&quot;&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; font-weight: normal;&quot;&gt;&lt;font style=&quot;font-size: 11px;&quot;&gt;&lt;font style=&quot;&quot;&gt;&lt;span style=&quot;color: rgb(81, 46, 95); font-family: Helvetica; text-align: center; background-color: rgb(236, 236, 236);&quot;&gt;智能体系统&lt;/span&gt;的中枢大脑&lt;/font&gt;&lt;font style=&quot;&quot;&gt;，主控智能体承接态势事件，实现作战任务自主分解与多域协同调度，并作为人机交互中枢精准响应指挥员的各类战术询问与决策答疑&lt;/font&gt;&lt;/font&gt;&lt;/span&gt;&lt;/span&gt;" vertex="1">
          <mxGeometry height="110" width="380" x="-130" y="-490" as="geometry" />
        </mxCell>
        <mxCell id="AGT_STAGE2" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#A569BD;strokeWidth=1.2;dashed=1;dashPattern=4 4;fontColor=#512E5F;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="阶段二：多域联合研判 " vertex="1">
          <mxGeometry height="150" width="1080" x="-470" y="-220" as="geometry" />
        </mxCell>
        <mxCell id="AGT_MARITIME" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="海防研判智能体&lt;div&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; color: rgb(27, 27, 30); font-family: Inter, sans-serif; text-align: start; background-color: rgb(245, 245, 245);&quot;&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; font-weight: normal;&quot;&gt;&lt;font style=&quot;font-size: 11px;&quot;&gt;多目标并发式意图分析与异常综合研判&lt;/font&gt;&lt;/span&gt;&lt;/span&gt;&lt;/div&gt;" vertex="1">
          <mxGeometry height="60" width="260" x="-450" y="-170" as="geometry" />
        </mxCell>
        <mxCell id="OP_INTENT_EVAL" parent="1" style="shape=process;whiteSpace=wrap;html=1;backgroundOutline=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="意图识别算子" vertex="1">
          <mxGeometry height="60" width="260" x="-60" y="-170" as="geometry" />
        </mxCell>
        <mxCell id="OP_THREAT_EVAL" parent="1" style="shape=process;whiteSpace=wrap;html=1;backgroundOutline=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="威胁评估算子" vertex="1">
          <mxGeometry height="60" width="260" x="330" y="-170" as="geometry" />
        </mxCell>
        <mxCell id="AGT_STAGE3" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#A569BD;strokeWidth=1.2;dashed=1;dashPattern=4 4;fontColor=#512E5F;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="阶段三：态势装配与态势综合 " vertex="1">
          <mxGeometry height="150" width="1080" x="-470" y="-30" as="geometry" />
        </mxCell>
        <mxCell id="OP_SIT_SYNTH" parent="1" style="shape=process;whiteSpace=wrap;html=1;backgroundOutline=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="态势综合算子" vertex="1">
          <mxGeometry height="60" width="300" x="-360" y="20" as="geometry" />
        </mxCell>
        <mxCell id="AGT_PRESENT" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="多模态态势装配智能体&lt;div&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; color: rgb(27, 27, 30); font-family: Inter, sans-serif; text-align: start; background-color: rgb(245, 245, 245);&quot;&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; font-weight: normal;&quot;&gt;&lt;font style=&quot;font-size: 11px;&quot;&gt;自动化装配多模态研判卡片，&lt;/font&gt;&lt;/span&gt;&lt;/span&gt;&lt;/div&gt;&lt;div&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; color: rgb(27, 27, 30); font-family: Inter, sans-serif; text-align: start; background-color: rgb(245, 245, 245);&quot;&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; font-weight: normal;&quot;&gt;&lt;font style=&quot;font-size: 11px;&quot;&gt;向指挥大屏推送一体化研判看板&lt;/font&gt;&lt;/span&gt;&lt;/span&gt;&lt;/div&gt;" vertex="1">
          <mxGeometry height="60" width="320" x="160" y="20" as="geometry" />
        </mxCell>
        <mxCell id="AGT_STAGE4" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#A569BD;strokeWidth=1.2;dashed=1;dashPattern=4 4;fontColor=#512E5F;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="阶段四：校验与方案筹划 " vertex="1">
          <mxGeometry height="421.5" width="475" x="-370" y="300" as="geometry" />
        </mxCell>
        <mxCell id="AGT_ROLE" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="合规审查与方案生成智能体&lt;div&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; color: rgb(27, 27, 30); font-family: Inter, sans-serif; text-align: start; background-color: rgb(245, 245, 245);&quot;&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; font-weight: normal;&quot;&gt;&lt;font style=&quot;font-size: 11px;&quot;&gt;严格锚定执法权限与交战规则约束边界，动态生成行动方案&lt;/font&gt;&lt;/span&gt;&lt;/span&gt;&lt;/div&gt;" vertex="1">
          <mxGeometry height="70" width="250" x="-285" y="400" as="geometry" />
        </mxCell>
        <mxCell id="OP_COA_SOLVER" parent="1" style="shape=process;whiteSpace=wrap;html=1;backgroundOutline=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="方案生成算子" vertex="1">
          <mxGeometry height="60" width="250" x="-285" y="591.5" as="geometry" />
        </mxCell>
        <mxCell id="AGT_LOWER" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=light-dark(#f5eef8, #121212);strokeColor=#A569BD;strokeWidth=1.5;fontColor=#512E5F;fontSize=13;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;gradientColor=none;dashed=1;" value="" vertex="1">
          <mxGeometry height="1010" width="1120" x="-480" y="990" as="geometry" />
        </mxCell>
        <mxCell id="AGT_STAGE5" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#A569BD;strokeWidth=1.2;dashed=1;dashPattern=4 4;fontColor=#512E5F;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="【阶段五：执行监控与战术动态重规划】" vertex="1">
          <mxGeometry height="320" width="410" x="-460" y="1060" as="geometry" />
        </mxCell>
        <mxCell id="AGT_MONITOR" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="态势跟踪监控智能体&lt;div&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; color: rgb(27, 27, 30); font-family: Inter, sans-serif; text-align: start; background-color: rgb(245, 245, 245);&quot;&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; font-weight: normal;&quot;&gt;&lt;font style=&quot;font-size: 11px;&quot;&gt;精准捕获目标对抗逃逸与战术执行偏差，为动态重规划提供触发依据&lt;/font&gt;&lt;/span&gt;&lt;/span&gt;&lt;/div&gt;" vertex="1">
          <mxGeometry height="65" width="340" x="-420" y="1100" as="geometry" />
        </mxCell>
        <mxCell id="AGT_REPLAN" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="战术动态重规划智能体&lt;br&gt;&lt;font style=&quot;font-size: 11px; font-weight: normal;&quot;&gt;方案自适应重算与增援规划&lt;/font&gt;" vertex="1">
          <mxGeometry height="65" width="350" x="-420" y="1267.5" as="geometry" />
        </mxCell>
        <mxCell id="AGT_STAGE6" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#A569BD;strokeWidth=1.2;dashed=1;dashPattern=4 4;fontColor=#512E5F;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="【阶段六：文书总结与知识增强】" vertex="1">
          <mxGeometry height="280" width="510" x="110" y="1370" as="geometry" />
        </mxCell>
        <mxCell id="AGT_DOC" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="文书与报告生成智能体&lt;br&gt;&lt;font style=&quot;font-size: 11px; font-weight: normal;&quot;&gt;生成复盘简报&lt;/font&gt;" vertex="1">
          <mxGeometry height="65" width="340" x="190" y="1408" as="geometry" />
        </mxCell>
        <mxCell id="AGT_EVOLVE" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#8E44AD;strokeWidth=1.5;fontColor=#512E5F;fontStyle=1;fontSize=12;" value="知识增强智能体&lt;div&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; color: rgb(27, 27, 30); font-family: Inter, sans-serif; text-align: start; background-color: rgb(245, 245, 245);&quot;&gt;&lt;span class=&quot;ng-star-inserted&quot; style=&quot;-webkit-tap-highlight-color: transparent; box-sizing: border-box; font-weight: normal;&quot;&gt;&lt;font style=&quot;font-size: 11px;&quot;&gt;吸收战后复盘的专家打分与纠偏标注，提炼新战法与实体，沉淀反哺战术知识图谱实现自主演进闭环&lt;/font&gt;&lt;/span&gt;&lt;/span&gt;&lt;/div&gt;" vertex="1">
          <mxGeometry height="65" width="350" x="190" y="1550" as="geometry" />
        </mxCell>
        <mxCell id="KG_TIER" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#E8F8F5;strokeColor=#27AE60;strokeWidth=1.5;fontColor=#922B21;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="【战术知识图谱】" vertex="1">
          <mxGeometry height="180" width="1080" x="-460" y="1730" as="geometry" />
        </mxCell>
        <mxCell id="DB_TACTICAL_KG" parent="1" style="shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;size=15;fillColor=#E8F8F5;strokeColor=#27AE60;strokeWidth=1.5;fontColor=#922B21;fontStyle=1;fontSize=12;" value="战术知识图谱&lt;br&gt;实体网络/预案/资产拓扑/战术战法" vertex="1">
          <mxGeometry height="85" width="660" x="-250" y="1785" as="geometry" />
        </mxCell>
        <mxCell id="DET" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#EBF5FB;strokeColor=#2980B9;strokeWidth=2.5;fontColor=#154360;fontSize=14;fontStyle=1;align=center;verticalAlign=top;spacingTop=12;arcSize=4;" value="&lt;span style=&quot;color: rgb(81, 46, 95); font-size: 22px;&quot;&gt;无人协同平台&lt;/span&gt;" vertex="1">
          <mxGeometry height="300" width="590" x="2970" y="350" as="geometry" />
        </mxCell>
        <mxCell id="UAV_DEVICES" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#1F618D;strokeWidth=2;fontColor=#154360;fontStyle=1;fontSize=13;" value="无人协同装备与任务载荷池&lt;br/&gt;无人机/无人艇/巡逻艇/水炮/干扰设备/遥测与取证" vertex="1">
          <mxGeometry height="150" width="380" x="3075" y="425" as="geometry" />
        </mxCell>
        <mxCell id="C2" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FEFBF0;strokeColor=#D4AC0D;strokeWidth=2.5;fontColor=#7D6608;fontSize=14;fontStyle=1;align=center;verticalAlign=top;spacingTop=12;arcSize=4;" value="&lt;span style=&quot;color: rgb(81, 46, 95); font-size: 22px;&quot;&gt;边海指控平台&lt;/span&gt;" vertex="1">
          <mxGeometry height="2180" width="1560" x="1190" y="-670" as="geometry" />
        </mxCell>
        <mxCell id="C2_STAGE1" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#5DADE2;strokeWidth=1.2;dashed=1;dashPattern=3 3;fontColor=#1B4F72;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="阶段一：全域感知接入 " vertex="1">
          <mxGeometry height="460" width="360" x="2240" y="-570" as="geometry" />
        </mxCell>
        <mxCell id="C2_SENSORS" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#2980B9;strokeWidth=1.5;fontColor=#1B4F72;fontStyle=1;fontSize=12;" value="多源感知传感器&lt;br/&gt;雷达/AIS/ADS-B/频谱/声呐" vertex="1">
          <mxGeometry height="50" width="250" x="2301" y="-525" as="geometry" />
        </mxCell>
        <mxCell id="C2_FUSION" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#2980B9;strokeWidth=1.5;fontColor=#1B4F72;fontStyle=1;fontSize=12;" value="航迹融合与时空对齐引擎" vertex="1">
          <mxGeometry height="50" width="250" x="2301" y="-445" as="geometry" />
        </mxCell>
        <mxCell id="C2_CUE" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#2980B9;strokeWidth=1.5;fontColor=#1B4F72;fontStyle=1;fontSize=12;" value="雷达光电联动自动抓拍&lt;br/&gt;视觉特征提取" vertex="1">
          <mxGeometry height="50" width="250" x="2301" y="-365" as="geometry" />
        </mxCell>
        <mxCell id="C2_ANOMALY" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#2980B9;strokeWidth=1.5;fontColor=#1B4F72;fontStyle=1;fontSize=12;" value="轻量级异常模式初筛引擎&lt;br/&gt;越界/超速/关AIS/突变" vertex="1">
          <mxGeometry height="50" width="250" x="2301" y="-285" as="geometry" />
        </mxCell>
        <mxCell id="C2_STAGE3" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#F1C40F;strokeWidth=1.2;dashed=1;dashPattern=3 3;fontColor=#7D6608;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="【阶段三：态势大屏呈现与决策】" vertex="1">
          <mxGeometry height="397" width="620" x="1310" y="-80" as="geometry" />
        </mxCell>
        <mxCell id="C2_CONSOLE" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#B7950B;strokeWidth=1.5;fontColor=#7D6608;fontStyle=1;fontSize=12;" value="指挥大屏与人机交互平台&lt;div&gt;&lt;br&gt;态势/研判卡片/AI助手&lt;/div&gt;" vertex="1">
          <mxGeometry height="110" width="520" x="1340" y="-10" as="geometry" />
        </mxCell>
        <mxCell id="C2_HITL" parent="1" style="rhombus;whiteSpace=wrap;html=1;fillColor=#FDEDEC;strokeColor=#E74C3C;strokeWidth=2;fontColor=#78281F;fontStyle=1;fontSize=12;" value="值班员常规询问&lt;br/&gt;与指挥决策门禁" vertex="1">
          <mxGeometry height="80" width="240" x="1670" y="165" as="geometry" />
        </mxCell>
        <mxCell id="C2_STAGE4_5" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#F1C40F;strokeWidth=1.2;dashed=1;dashPattern=3 3;fontColor=#7D6608;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="【指挥调度中心与态势终结判定】" vertex="1">
          <mxGeometry height="310" width="800" x="1860" y="370" as="geometry" />
        </mxCell>
        <mxCell id="C2_DISPATCH" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#B7950B;strokeWidth=1.5;fontColor=#7D6608;fontStyle=1;fontSize=12;" value="指挥调度指令中心&lt;br/&gt;下发协同调度任务" vertex="1">
          <mxGeometry height="60" width="250" x="1890" y="470" as="geometry" />
        </mxCell>
        <mxCell id="C2_TERMINATE" parent="1" style="rhombus;whiteSpace=wrap;html=1;fillColor=#FDEDEC;strokeColor=#E74C3C;strokeWidth=2;fontColor=#78281F;fontStyle=1;fontSize=12;" value="现场态势终结判定&lt;br/&gt;目标受控/强制驱离/脱险" vertex="1">
          <mxGeometry height="80" width="240" x="2330" y="560" as="geometry" />
        </mxCell>
        <mxCell id="C2_STAGE6" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#F1C40F;strokeWidth=1.2;dashed=1;dashPattern=3 3;fontColor=#7D6608;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="【阶段六：法定证据链存证与复盘】" vertex="1">
          <mxGeometry height="190" width="457.5" x="1260" y="750" as="geometry" />
        </mxCell>
        <mxCell id="C2_REVIEW" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#B7950B;strokeWidth=1.5;fontColor=#7D6608;fontStyle=1;fontSize=12;" value="复盘评估与专家反馈席&lt;br/&gt;效能评定/标注纠偏/战术沉淀" vertex="1">
          <mxGeometry height="60" width="240" x="1337.5" y="815" as="geometry" />
        </mxCell>
        <mxCell id="C2_DB" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#E8F8F5;strokeColor=#27AE60;strokeWidth=1.5;fontColor=#196F3D;fontSize=12;fontStyle=1;align=center;verticalAlign=top;spacingTop=8;" value="【指控平台数据库】" vertex="1">
          <mxGeometry height="160" width="1200" x="1330" y="1220" as="geometry" />
        </mxCell>
        <mxCell id="C2_DATABASE" parent="1" style="shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;size=15;fillColor=#E8F8F5;strokeColor=#27AE60;strokeWidth=1.5;dashed=1;dashPattern=4 4;fontColor=#196F3D;fontStyle=1;fontSize=12;" value="指控平台数据库&lt;br/&gt;白名单/防区信息/气象海况/历史卷宗/执法规则" vertex="1">
          <mxGeometry height="80" width="540" x="1620" y="1270" as="geometry" />
        </mxCell>
        <mxCell id="e1" edge="1" parent="1" source="C2_SENSORS" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=#2C3E50;strokeWidth=1.5;endArrow=classic;exitX=0.5;exitY=1;entryX=0.5;entryY=0;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;" target="C2_FUSION" value="原始信号流">
          <mxGeometry relative="1" as="geometry" />
        </mxCell>
        <mxCell id="e2" edge="1" parent="1" source="C2_FUSION" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=#2C3E50;strokeWidth=1.5;endArrow=classic;exitX=0.5;exitY=1;entryX=0.5;entryY=0;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;" target="C2_CUE" value="单目标连续航迹">
          <mxGeometry relative="1" as="geometry" />
        </mxCell>
        <mxCell id="e3" edge="1" parent="1" source="C2_CUE" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=#2C3E50;strokeWidth=1.5;endArrow=classic;exitX=0.5;exitY=1;entryX=0.5;entryY=0;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;" target="C2_ANOMALY" value="带光学特征综合航迹">
          <mxGeometry relative="1" as="geometry" />
        </mxCell>
        <mxCell id="e4" edge="1" parent="1" source="C2_ANOMALY" style="rounded=1;strokeColor=#2C3E50;strokeWidth=1.5;endArrow=none;exitX=0.5;exitY=1;entryX=0.5;entryY=0;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;endFill=0;entryDx=0;entryDy=0;" target="DHexT6MCyjwebw9HasI9-4" value="标准化事件流">
          <mxGeometry relative="1" as="geometry">
            <mxPoint x="1536" y="-3.0000000000001137" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e7" edge="1" parent="1" source="DHexT6MCyjwebw9HasI9-4" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=0;exitY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;entryX=0.5;entryY=0;entryDx=0;entryDy=0;" target="AGT_SUPERVISOR" value=" ">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="2020" y="-166.94" />
              <mxPoint x="2020" y="-540" />
              <mxPoint x="60" y="-540" />
            </Array>
            <mxPoint x="1416" y="36.999999999999886" as="sourcePoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="zXFAp8Dr0OaomY7bCfmQ-3" connectable="0" parent="e7" style="edgeLabel;html=1;align=center;verticalAlign=middle;resizable=0;points=[];" value="标记黑白名单的增量事件流推送至主控智能体" vertex="1">
          <mxGeometry relative="1" x="-0.9106" y="2" as="geometry">
            <mxPoint x="-1" as="offset" />
          </mxGeometry>
        </mxCell>
        <mxCell id="NzT9KTD9_TTuTTy_18jo-1" connectable="0" parent="e7" style="edgeLabel;html=1;align=center;verticalAlign=middle;resizable=0;points=[];" value="以JSON数组的形式1秒推送一次，每个元素为相对上一秒该目标的增量航迹信息" vertex="1">
          <mxGeometry relative="1" x="0.8868" y="-1" as="geometry">
            <mxPoint x="111" as="offset" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e8" edge="1" parent="1" source="AGT_SUPERVISOR" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=0;exitY=0.5;entryX=0.5;entryY=0;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;" target="AGT_MARITIME" value="海防任务分解分派">
          <mxGeometry relative="1" x="-0.5604" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="-320" y="-435" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="NzT9KTD9_TTuTTy_18jo-2" connectable="0" parent="e8" style="edgeLabel;html=1;align=center;verticalAlign=middle;resizable=0;points=[];" value="根据防区划分推送指定目标的航迹信息&lt;div&gt;以及该目标的相关历史信息注入海防智能体上下文&lt;/div&gt;" vertex="1">
          <mxGeometry relative="1" x="-0.0029" y="-1" as="geometry">
            <mxPoint x="1" y="8" as="offset" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e9" edge="1" parent="1" style="edgeStyle=orthogonalEdgeStyle;rounded=1;dashed=1;dashPattern=8 8;strokeColor=#1E8449;strokeWidth=2.5;endArrow=classic;exitX=0;exitY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;" value="   API-DATA: 防区/航迹/天气查询等">
          <mxGeometry relative="1" x="-0.9046" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="-900" y="-143" />
              <mxPoint x="-900" y="2117" />
              <mxPoint x="1701" y="2117" />
            </Array>
            <mxPoint x="-449.99999999999955" y="-143" as="sourcePoint" />
            <mxPoint x="1701" y="1347" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e10" edge="1" parent="1" source="AGT_MARITIME" style="edgeStyle=orthogonalEdgeStyle;rounded=1;dashed=1;dashPattern=8 8;strokeColor=#1E8449;strokeWidth=2.5;endArrow=classic;exitX=0;exitY=0.75;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;fillColor=#B3FF66;" target="DB_TACTICAL_KG" value="API-KG: 目标背景信息、目标航向上&#xa;我方的关键设施检索">
          <mxGeometry relative="1" x="-0.812" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="-450" y="-119.97" />
              <mxPoint x="-890" y="-119.97" />
              <mxPoint x="-890" y="1830.03" />
            </Array>
            <mxPoint x="-730" y="-110" as="sourcePoint" />
            <mxPoint x="-570.9999999999991" y="815" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e11" edge="1" parent="1" source="AGT_MARITIME" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=1;exitY=0.5;entryX=0;entryY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;startArrow=classic;startFill=1;" target="OP_INTENT_EVAL" value="多目标并行调用">
          <mxGeometry relative="1" as="geometry" />
        </mxCell>
        <mxCell id="e12" edge="1" parent="1" source="AGT_MARITIME" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;entryX=0;entryY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitX=0.75;exitY=1;exitDx=0;exitDy=0;startArrow=classic;startFill=1;" target="OP_THREAT_EVAL" value="动机属性与意图研判">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="-255" y="-90" />
              <mxPoint x="310" y="-90" />
              <mxPoint x="310" y="-140" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e13" edge="1" parent="1" source="AGT_STAGE2" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=0.139;exitY=0.733;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;exitPerimeter=0;" target="AGT_PRESENT" value="得出多目标威胁定级与置信度">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="-319.92" y="-50" />
              <mxPoint x="300" y="-50" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e14" edge="1" parent="1" source="AGT_PRESENT" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=0;exitY=0.5;entryX=1;entryY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;startArrow=classic;startFill=1;entryDx=0;entryDy=0;exitDx=0;exitDy=0;" target="OP_SIT_SYNTH" value="调用态势综合算子&#xa;返回多目标综合态势">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="110" y="50" />
              <mxPoint x="110" y="50" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e16" edge="1" parent="1" source="AGT_PRESENT" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=1;exitY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;entryX=0;entryY=0.5;entryDx=0;entryDy=0;" target="C2_CONSOLE" value="推送多目标综合态势至指控平台">
          <mxGeometry relative="1" x="-0.7803" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="480" y="45" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e17" edge="1" parent="1" source="C2_CONSOLE" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=0.863;exitY=0.995;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;exitPerimeter=0;" target="C2_HITL" value="提交审核">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="1790.06" y="99.49000000000001" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e18" edge="1" parent="1" source="C2_HITL" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=0.5;exitY=1;entryX=0.5;entryY=0;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;" target="C2_REVIEW" value="不予处置与误报核销">
          <mxGeometry relative="1" x="-0.9003" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="1790.06" y="390" />
              <mxPoint x="1457.47" y="390" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e19" edge="1" parent="1" source="C2_HITL" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=0;exitY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;" target="AGT_ROLE" value="【确认处置】下达授权与战术约束">
          <mxGeometry relative="1" x="-0.8765" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="1670" y="209.97" />
              <mxPoint x="-220" y="209.97" />
            </Array>
            <mxPoint x="1650" y="209.99999999999955" as="sourcePoint" />
            <mxPoint x="-120" y="439.99999999999955" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e21" edge="1" parent="1" source="AGT_ROLE" style="edgeStyle=orthogonalEdgeStyle;rounded=1;dashed=1;dashPattern=8 8;strokeColor=#1E8449;strokeWidth=2.5;endArrow=classic;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;entryX=0.005;entryY=0.298;entryDx=0;entryDy=0;entryPerimeter=0;" target="DB_TACTICAL_KG" value="  API-KG: 标准战法检索">
          <mxGeometry relative="1" x="-0.8026" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="-659.89" y="419.97" />
              <mxPoint x="-659.89" y="1810.03" />
              <mxPoint x="-250" y="1810.03" />
            </Array>
            <mxPoint x="50" y="410" as="sourcePoint" />
            <mxPoint x="-240" y="1813.75" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e23" edge="1" parent="1" source="OP_COA_SOLVER" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=0.5;exitY=0;entryX=0.5;entryY=1;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;entryDx=0;entryDy=0;exitDx=0;exitDy=0;startArrow=classic;startFill=1;" target="AGT_ROLE" value="解算拦截时序">
          <mxGeometry relative="1" x="0.177" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="-160" y="520" />
              <mxPoint x="-160" y="520" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e24" edge="1" parent="1" source="AGT_ROLE" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=1;exitY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;" target="C2_CONSOLE" value="方案推送至指控平台">
          <mxGeometry relative="1" x="-0.916" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="250" y="435" />
              <mxPoint x="250" y="260.03" />
              <mxPoint x="1350" y="260.03" />
            </Array>
            <mxPoint x="190" y="375" as="sourcePoint" />
            <mxPoint x="1290" y="41.5" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e25" edge="1" parent="1" source="C2_CONSOLE" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=1;exitY=0.5;entryX=0.5;entryY=0;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;" target="C2_DISPATCH" value="值班员终审与方案微调">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="1860" y="50" />
              <mxPoint x="2015" y="50" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e26" edge="1" parent="1" source="C2_DISPATCH" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=0;exitY=0.5;entryX=0.524;entryY=0.026;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;entryDx=0;entryDy=0;exitDx=0;exitDy=0;entryPerimeter=0;" target="AGT_MONITOR" value="协同方案与调度计划">
          <mxGeometry relative="1" x="-0.9342" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="980" y="500" />
              <mxPoint x="980" y="870" />
              <mxPoint x="-241.82999999999998" y="870" />
            </Array>
            <mxPoint x="1900" y="488" as="sourcePoint" />
            <mxPoint x="85" y="1110" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e27" edge="1" parent="1" source="C2_DISPATCH" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=#1B4F72;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=1;exitY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;" target="UAV_DEVICES" value="协同调度任务推送无人平台">
          <mxGeometry relative="1" x="-0.7861" y="10" as="geometry">
            <mxPoint as="offset" />
            <Array as="points" />
            <mxPoint x="1900" y="622" as="sourcePoint" />
            <mxPoint x="1130" y="515" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e28" edge="1" parent="1" source="C2_DATABASE" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=#1E8449;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=0;exitY=0;entryX=1;entryY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=27.5;exitPerimeter=0;dashed=1;dashPattern=8 8;" target="AGT_MONITOR" value="API-DATA: 实时监视任务的执行情况">
          <mxGeometry relative="1" x="0.754" y="-3" as="geometry">
            <mxPoint y="1" as="offset" />
            <Array as="points">
              <mxPoint x="1620" y="1300" />
              <mxPoint x="740" y="1300" />
              <mxPoint x="740" y="1132.5" />
            </Array>
            <mxPoint x="740" y="766.0000000000002" as="sourcePoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e29" edge="1" parent="1" source="AGT_MONITOR" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=#2C3E50;strokeWidth=1.5;endArrow=classic;exitX=0.517;exitY=1.01;entryX=0.5;entryY=0;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;exitPerimeter=0;entryDx=0;entryDy=0;" target="AGT_REPLAN" value="捕获逃逸对抗偏差">
          <mxGeometry relative="1" as="geometry" />
        </mxCell>
        <mxCell id="e30" edge="1" parent="1" source="AGT_REPLAN" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=1;exitY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;" value="推送动态重规划方案">
          <mxGeometry relative="1" x="-0.9105" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="510.05999999999995" y="1300.03" />
              <mxPoint x="510.05999999999995" y="370.03" />
              <mxPoint x="1410" y="370.03" />
            </Array>
            <mxPoint x="510" y="916.5000000000002" as="sourcePoint" />
            <mxPoint x="1410.2" y="100" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e31" edge="1" parent="1" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=#2C3E50;strokeWidth=1.5;endArrow=classic;exitX=0;exitY=0.5;entryX=1;entryY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;entryDx=0;entryDy=0;exitDx=0;exitDy=0;" target="C2_TERMINATE" value="目标受控/驱离/脱险">
          <mxGeometry relative="1" x="0.7551" as="geometry">
            <mxPoint as="offset" />
            <Array as="points" />
            <mxPoint x="3075" y="539.9999999999998" as="sourcePoint" />
            <mxPoint x="2570" y="639.9999999999998" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e32" edge="1" parent="1" source="C2_TERMINATE" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=0.5;exitY=1;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;entryX=0.807;entryY=0.05;entryDx=0;entryDy=0;entryPerimeter=0;" target="C2_DATABASE" value="触发战后复盘存证">
          <mxGeometry relative="1" as="geometry">
            <Array as="points" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e33" edge="1" parent="1" source="UAV_DEVICES" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=0.773;exitY=1.001;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;exitPerimeter=0;" target="C2_DATABASE" value=" ">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="3368.65" y="730" />
              <mxPoint x="3370.06" y="730" />
              <mxPoint x="3370.06" y="1316.35" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="zXFAp8Dr0OaomY7bCfmQ-11" connectable="0" parent="e33" style="edgeLabel;html=1;align=center;verticalAlign=middle;resizable=0;points=[];" value="&lt;span style=&quot;color: rgb(25, 111, 61); font-size: 12px; font-weight: 700; white-space: normal; background-color: rgb(236, 236, 236);&quot;&gt;执行记录保存&lt;/span&gt;" vertex="1">
          <mxGeometry relative="1" x="-0.8723" as="geometry">
            <mxPoint y="20" as="offset" />
          </mxGeometry>
        </mxCell>
        <mxCell id="e34" edge="1" parent="1" source="C2_DATABASE" style="edgeStyle=orthogonalEdgeStyle;rounded=1;dashed=1;dashPattern=8 8;strokeColor=#1E8449;strokeWidth=2.5;endArrow=none;exitX=0.114;exitY=0.951;entryX=0.5;entryY=1;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;exitPerimeter=0;startArrow=classic;startFill=1;endFill=0;" target="AGT_DOC" value="API-DATA: 存证日志提取">
          <mxGeometry relative="1" x="0.7529" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="1681.5900000000001" y="1490" />
              <mxPoint x="360.05999999999995" y="1490" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e35" edge="1" parent="1" source="AGT_DOC" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;exitX=1;exitY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;" target="C2_REVIEW" value="自动生成文书与简报">
          <mxGeometry relative="1" x="-0.8841" y="1" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="870" y="1440.49" />
              <mxPoint x="870" y="1110.03" />
              <mxPoint x="1380" y="1110.03" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e36" edge="1" parent="1" source="C2_REVIEW" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=2.5;endArrow=classic;fontStyle=1;exitX=0.75;exitY=1;entryX=1;entryY=0.5;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;entryDx=0;entryDy=0;" target="AGT_EVOLVE" value="专家效能打分与纠错标注">
          <mxGeometry relative="1" x="-0.8786" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="1520" y="875" />
              <mxPoint x="1520" y="1120.03" />
              <mxPoint x="1010" y="1120.03" />
              <mxPoint x="1010" y="1582.49" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="e37" edge="1" parent="1" source="AGT_EVOLVE" style="edgeStyle=orthogonalEdgeStyle;rounded=1;dashed=1;dashPattern=4 4;strokeColor=light-dark(#1E8449,#1E8449);strokeWidth=2.5;endArrow=classic;exitX=0.5;exitY=1;entryX=0.932;entryY=0.047;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;exitDx=0;exitDy=0;entryDx=0;entryDy=0;entryPerimeter=0;" target="DB_TACTICAL_KG" value="API-KG: 新战法与实体沉淀入库">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="365.12" y="1740" />
              <mxPoint x="365.12" y="1740" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="DHexT6MCyjwebw9HasI9-4" parent="1" style="rounded=1;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#2980B9;strokeWidth=1.5;fontColor=#1B4F72;fontStyle=1;fontSize=12;" value="黑白名单标记" vertex="1">
          <mxGeometry height="50" width="250" x="2301" y="-192" as="geometry" />
        </mxCell>
        <mxCell id="DHexT6MCyjwebw9HasI9-8" edge="1" parent="1" source="AGT_SUPERVISOR" style="edgeStyle=orthogonalEdgeStyle;rounded=1;strokeColor=default;strokeWidth=1.5;endArrow=classic;labelBackgroundColor=#FFFFFF;spacing=2;fontSize=11;jumpStyle=arc;jumpSize=6;startArrow=classic;startFill=1;" target="C2_CONSOLE" value="指挥员自然语音询问&#xa;主控智能体回复">
          <mxGeometry relative="1" x="0.6677" as="geometry">
            <mxPoint as="offset" />
            <Array as="points">
              <mxPoint x="1465.03" y="-435" />
            </Array>
            <mxPoint x="820" y="-110" as="sourcePoint" />
            <mxPoint x="1500" y="310" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="zXFAp8Dr0OaomY7bCfmQ-5" edge="1" parent="1" style="edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=1;exitX=0.38;exitY=0.986;exitDx=0;exitDy=0;elbow=vertical;dashed=1;strokeColor=#1E8449;exitPerimeter=0;strokeWidth=2.5;dashPattern=8 8;">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="14.41" y="-321.97" />
              <mxPoint x="-920" y="-321.97" />
              <mxPoint x="-920" y="2148.03" />
              <mxPoint x="1740" y="2148.03" />
              <mxPoint x="1740" y="1355.28" />
            </Array>
            <mxPoint x="14.399999999999864" y="-373.5400000000001" as="sourcePoint" />
            <mxPoint x="1740" y="1348" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="zXFAp8Dr0OaomY7bCfmQ-6" connectable="0" parent="zXFAp8Dr0OaomY7bCfmQ-5" style="edgeLabel;html=1;align=center;verticalAlign=middle;resizable=0;points=[];" value="API-DATA: 防区信息/涉案前科/目标的最新历史航迹等" vertex="1">
          <mxGeometry relative="1" x="-0.9499" as="geometry">
            <mxPoint x="-27" as="offset" />
          </mxGeometry>
        </mxCell>
        <mxCell id="zXFAp8Dr0OaomY7bCfmQ-7" edge="1" parent="1" source="AGT_SUPERVISOR" style="edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=1;exitX=0.5;exitY=1;exitDx=0;exitDy=0;elbow=vertical;strokeColor=#1E8449;dashed=1;strokeWidth=2.5;dashPattern=8 8;entryX=0.003;entryY=0.763;entryDx=0;entryDy=0;entryPerimeter=0;" target="DB_TACTICAL_KG">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="60" y="-310" />
              <mxPoint x="-909.9" y="-310" />
              <mxPoint x="-909.9" y="1849.9" />
            </Array>
            <mxPoint x="60" y="-410" as="sourcePoint" />
            <mxPoint x="-210" y="1850" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="zXFAp8Dr0OaomY7bCfmQ-8" connectable="0" parent="zXFAp8Dr0OaomY7bCfmQ-7" style="edgeLabel;html=1;align=center;verticalAlign=middle;resizable=0;points=[];" value="API-KG: 战术知识图谱多跳与语义检索、目标背景、战术战法检索等" vertex="1">
          <mxGeometry relative="1" x="-0.9405" y="-1" as="geometry">
            <mxPoint as="offset" />
          </mxGeometry>
        </mxCell>
        <mxCell id="zXFAp8Dr0OaomY7bCfmQ-9" edge="1" parent="1" style="edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=1;exitX=0;exitY=0.75;exitDx=0;exitDy=0;elbow=vertical;strokeColor=#1E8449;dashed=1;dashPattern=8 8;strokeWidth=2.5;">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="-880" y="449.5" />
              <mxPoint x="-880" y="2097.03" />
              <mxPoint x="1720" y="2097.03" />
              <mxPoint x="1720" y="1347.78" />
              <mxPoint x="1720.42" y="1347.78" />
            </Array>
            <mxPoint x="-285" y="449.5" as="sourcePoint" />
            <mxPoint x="1720.4174757281553" y="1347" as="targetPoint" />
          </mxGeometry>
        </mxCell>
        <mxCell id="zXFAp8Dr0OaomY7bCfmQ-10" connectable="0" parent="zXFAp8Dr0OaomY7bCfmQ-9" style="edgeLabel;html=1;align=center;verticalAlign=middle;resizable=0;points=[];" value="API-DATA：检索法律红线、武力边界；&lt;div&gt;API-DATA：可用装备工况和就绪队列；&lt;/div&gt;&lt;div&gt;&amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp;API-DATA：防区风浪、流速、能见度等水文气象&lt;/div&gt;&lt;div&gt;&amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; &amp;nbsp; 对装备的影响，筛选符合条件的装备；&lt;/div&gt;&lt;div&gt;&lt;br&gt;&lt;/div&gt;" vertex="1">
          <mxGeometry relative="1" x="-0.9438" y="1" as="geometry">
            <mxPoint x="-13" y="17" as="offset" />
          </mxGeometry>
        </mxCell>
        <mxCell id="NzT9KTD9_TTuTTy_18jo-5" edge="1" parent="1" source="AGT_REPLAN" style="edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=1;exitX=0.5;exitY=1;exitDx=0;exitDy=0;elbow=vertical;strokeColor=#1E8449;dashed=1;dashPattern=8 8;strokeWidth=2.5;" target="C2_DATABASE">
          <mxGeometry relative="1" as="geometry">
            <Array as="points">
              <mxPoint x="-244.97" y="1352.52" />
              <mxPoint x="630" y="1352.52" />
              <mxPoint x="630" y="1320.03" />
            </Array>
          </mxGeometry>
        </mxCell>
        <mxCell id="NzT9KTD9_TTuTTy_18jo-6" connectable="0" parent="NzT9KTD9_TTuTTy_18jo-5" style="edgeLabel;html=1;align=center;verticalAlign=middle;resizable=0;points=[];" value="API-DEV: 现场最新态势与增援力量重查" vertex="1">
          <mxGeometry relative="1" x="-0.7134" y="1" as="geometry">
            <mxPoint x="-107" as="offset" />
          </mxGeometry>
        </mxCell>
        <mxCell id="NzT9KTD9_TTuTTy_18jo-7" edge="1" parent="1" source="AGT_REPLAN" style="edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=1;exitX=0.25;exitY=1;exitDx=0;exitDy=0;entryX=0.129;entryY=0.102;entryDx=0;entryDy=0;entryPerimeter=0;elbow=vertical;strokeColor=#1E8449;dashed=1;dashPattern=8 8;strokeWidth=2.5;" target="DB_TACTICAL_KG">
          <mxGeometry relative="1" as="geometry" />
        </mxCell>
        <mxCell id="NzT9KTD9_TTuTTy_18jo-8" connectable="0" parent="NzT9KTD9_TTuTTy_18jo-7" style="edgeLabel;html=1;align=center;verticalAlign=middle;resizable=0;points=[];" value="API-KG: 升级反制对策" vertex="1">
          <mxGeometry relative="1" x="-0.7631" y="-1" as="geometry">
            <mxPoint as="offset" />
          </mxGeometry>
        </mxCell>
      </root>
    </mxGraphModel>
  </diagram>
</mxfile>


新需求，阅读上述部分，按要求完成下述内容：
1.backend/app/agent/main.py为主控智能体
2.BorderCoastalDefense为指控平台
3.operator为通过fastapi实现的意图识别、威胁评估、方案生成算子，端口8005
4.指控平台每秒向redis（发布、订阅方式实现）推送多目标的增量航迹信息，结构为json数组形式，每个元素为单个目标距上次推送后
新增的航迹信息
5.主控智能体除了具备前端访问的同时，需要根据指控平台每秒发送的增量航迹信息自动激活主控智能体，调用海防智能体（作为工具调用）
6.主控智能体维护一个多目标的时间窗口队列，每秒收到的多目标的增量航迹信息增加到队列中，过时的信息自动删除
7.海防智能体是通过langgraph实现的状态图，内部先多目标并行调用意图识别算子，再并行调用威胁评估算子，最后激活多模态态势装配智能体
调用态势综合算子，最终将目标推送到BorderCoastalDefense指控平台，这部分通过websocket实现，这部分参考backend、frontend的websocket接口
8.backend将operator的算子封装成agent工具，工具内部通过http接口调用，存放在agent/tool下
