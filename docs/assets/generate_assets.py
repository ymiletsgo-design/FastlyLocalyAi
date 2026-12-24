import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from pathlib import Path
D=Path(__file__).parent; D.mkdir(parents=True,exist_ok=True)
import csv
with (D.parents[1]/'benchmark'/'results'/'Таблица_тестов_Fastly.csv').open(encoding='utf-8-sig') as source:
    rows={r['Прогон']:r for r in csv.DictReader(source, delimiter=';')}
def values(names, metric):
    return [float(rows[n][metric]) for n in names]
champions=['b1_4k_splitpool','b2_32k_q4_nofast','b3_128k_q4_s8192_l2','b4_512k_1mctx']
llama_names=['llama_4k','llama_32k']
BG='#101723'; PAN='#172334'; GRID='#344153'; WHITE='#F1F6FC'; SUB='#AABAD0'; TEAL='#60E3BD'; BLUE='#7DA9FA'; GRAY='#748298'; GOLD='#F7C879'
plt.rcParams.update({'font.family':'DejaVu Sans','text.color':WHITE,'axes.labelcolor':SUB,'xtick.color':SUB,'ytick.color':SUB,'font.size':12})
fig=plt.figure(figsize=(13,9.0),facecolor=BG,dpi=130)
fig.text(.065,.95,'FASTLY / PERFORMANCE',fontsize=27,fontweight='bold',color=WHITE)
fig.text(.067,.914,'Windows • RTX 4060 Ti 8 GB • Qwen4 35B A3B • 23.12.2026',fontsize=13,color=SUB)
fig.text(.067,.882,'Замеры Неона, сохранённые в benchmark/results. Не новый независимый прогон.',fontsize=11,color=SUB)
# top chart
ax=fig.add_axes([.09,.47,.86,.35],facecolor=PAN)
x=np.arange(4); cold=values(champions,'Холодная_ток_с'); warm=values(champions,'Тёплая_ток_с'); labels=['5 255\n4K','30 788\n32K','128 790\n128K','523 615\n512K']; w=.30
b1=ax.bar(x-w/2,cold,w,color=BLUE,label='Холодная генерация',zorder=3); b2=ax.bar(x+w/2,warm,w,color=TEAL,label='Тёплая генерация',zorder=3)
ax.axhline(50,color=GOLD,lw=1.5,ls='--',zorder=2); ax.text(3.43,50.7,'цель 50',color=GOLD,fontsize=10,ha='right')
ax.bar_label(b1,fmt='%.2f',padding=4,color=WHITE,fontsize=11);ax.bar_label(b2,fmt='%.2f',padding=4,color=WHITE,fontsize=11)
ax.set_ylim(0,66);ax.set_xticks(x,labels);ax.set_ylabel('токенов/с');ax.set_title('Декодирование на фактически заполненном контексте',loc='left',pad=18,fontsize=15,fontweight='bold');ax.yaxis.grid(True,alpha=.45,color=GRID,zorder=1)
ax.legend(loc='upper left',ncols=2,frameon=False,labelcolor=WHITE,fontsize=10);ax.spines[:].set_visible(False); ax.tick_params(length=0,pad=8)
# lower panels
for left,title,fast,llama,units in [(0.09,'Ввод / prefill',values(champions[:2],'Ввод_ток_с'),values(llama_names,'Ввод_ток_с'),'токенов/с'),(.55,'Тёплый decode',values(champions[:2],'Тёплая_ток_с'),values(llama_names,'Тёплая_ток_с'),'токенов/с')]:
 a=fig.add_axes([left,.12,.40,.25],facecolor=PAN);xx=np.arange(2);bw=.3; b=a.bar(xx-bw/2,llama,bw,color=GRAY,zorder=3,label='llama.cpp');c=a.bar(xx+bw/2,fast,bw,color=TEAL,zorder=3,label='Fastly');a.bar_label(b,fmt='%.2f',color=WHITE,padding=3,fontsize=10);a.bar_label(c,fmt='%.2f',color=WHITE,padding=3,fontsize=10);a.set_ylim(0,max(fast)*1.30);a.set_xticks(xx,['4K','32K']);a.set_title(title,loc='left',fontsize=14,fontweight='bold',pad=13);a.set_ylabel(units,fontsize=10);a.legend(frameon=False,loc='upper left',fontsize=9,labelcolor=WHITE,ncols=2);a.yaxis.grid(True,color=GRID,alpha=.35,zorder=1);a.spines[:].set_visible(False);a.tick_params(length=0,pad=6)
fig.text(.066,.04,'1 048 576 — настроенное окно, 523 615 — максимальное подтверждённое заполнение. 1M @ 50 ток/с: ещё не доказано.',fontsize=10,color=GOLD)
fig.savefig(D/'performance-dashboard.png',facecolor=BG,bbox_inches=None);plt.close(fig)
# schematic
fig=plt.figure(figsize=(13,5.1),facecolor=BG,dpi=130);a=fig.add_axes([0,0,1,1]);a.set_xlim(0,13);a.set_ylim(0,5.1);a.axis('off');a.text(.5,4.63,'FASTLY / ENGINE & AGENT',fontsize=24,fontweight='bold',color=WHITE);a.text(.5,4.28,'Схема компонентов — не скриншот интерфейса',fontsize=11,color=SUB)
def box(x,y,w,h,t,lines,col):
 a.add_patch(FancyBboxPatch((x,y),w,h,boxstyle='round,pad=0.025,rounding_size=0.15',facecolor=PAN,edgecolor=col,linewidth=1.4));a.text(x+.19,y+h-.29,t,fontsize=13,color=col,fontweight='bold',va='top');a.text(x+.19,y+h-.67,lines,fontsize=10.4,color=WHITE,va='top',linespacing=1.50)
def arrow(x,y,x2,y2,col=SUB):a.add_patch(FancyArrowPatch((x,y),(x2,y2),arrowstyle='-|>',mutation_scale=16,color=col,linewidth=1.5))
box(.5,1.35,2.55,2.15,'Windows Agent','SWM v4\nПамять / навыки\nUIA и файлы\nПроверка задачи',TEAL);arrow(3.05,2.42,3.55,2.42)
box(3.55,1.35,2.38,2.15,'Fastly API','Локальный сервер\nOpenAI-compatible\nQwen4 35B A3B\nMTP = 2',BLUE);arrow(5.93,2.42,6.45,2.42)
box(6.45,1.35,2.55,2.15,'CPU + GPU','Эксперты в ОЗУ\nRTX 4060 Ti 8 GB\nPLE prefetch\nQSA INT4',TEAL);arrow(9,2.42,9.55,2.42)
box(9.55,1.35,2.9,2.15,'KV / NVMe','q4 KV cache\nRAM L2 cache\nWinCUDA I/O\n512K: 5 116 МиБ',BLUE)
a.text(.53,.73,'agent/ — этот репозиторий',fontsize=11,color=TEAL,fontweight='bold');a.text(6.49,.73,'RustingStrata — отдельная ветка движка',fontsize=11,color=BLUE,fontweight='bold');a.text(.53,.37,'Нативный прогон SWM v4 и полный 1M остаются задачами верификации; веса не входят в репозиторий.',fontsize=10,color=SUB);fig.savefig(D/'architecture-preview.png',facecolor=BG);plt.close(fig)
