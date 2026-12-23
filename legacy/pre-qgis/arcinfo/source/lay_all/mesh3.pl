open(IN,"mesh2.lst") || die "Can't open mesh2.lst\n";
open(GEN1,">mesh1.gen") || die "can't open mesh1.gen\n";
open(CSV1,">mesh1.csv") || die "can't open mesh1.csv\n";
open(GEN2,">mesh2.gen") || die "can't open mesh2.gen\n";
open(CSV2,">mesh2.csv") || die "can't open mesh2.csv\n";
open(GEN3,">mesh3.gen") || die "can't open mesh3.gen\n";
open(CSV3,">mesh3.csv") || die "can't open mesh3.csv\n";
$count=1;
$count3=1;
while(<IN>){
	s/\s+$//;
	$mmm=substr($_,0,4);
	$mesh1{$mmm}=1;
	$x1=substr($_,2,2);
	$x2=substr($_,5,1);
	$y1=substr($_,0,2);
	$y2=substr($_,4,1);
	$xmin=($x1+100)+($x2*450/3600);
	$ymin=($y1*40/60)+($y2*300/3600);
	$xmax=$xmin+(450/3600);
	$ymax=$ymin+(300/3600);
	$xcen=$xmin+(225/3600);
	$ycen=$ymin+(150/3600);
	print GEN2 "$count,$xcen,$ycen\n";
	print GEN2 "$xmin,$ymin\n";
	print GEN2 "$xmin,$ymax\n";
	print GEN2 "$xmax,$ymax\n";
	print GEN2 "$xmax,$ymin\n";
	print GEN2 "$xmin,$ymin\n";
	print GEN2 "end\n";
	$m1=substr($_,0,4);
	$m2=substr($_,4,2);
	print CSV2 "$count,$_,$m1,$m2\n";
	$count++;
#	print "****** $_ \n";
	for($i=0;$i<10;$i++){
		for($j=0;$j<10;$j++){
			$mesh3=sprintf("%s%s%s",$_,$i,$j);
			$m3=sprintf("%s%s",$i,$j);
			$xmin3=$xmin+($j*45/3600);
			$ymin3=$ymin+($i*30/3600);
			$xmax3=$xmin3+(45/3600);
			$ymax3=$ymin3+(30/3600);
			$xcen3=$xmin3+(22.5/3600);
			$ycen3=$ymin3+(15/3600);
			print GEN3 "$count3,$xcen3,$ycen3\n";
			print GEN3 "$xmin3,$ymin3\n";
			print GEN3 "$xmin3,$ymax3\n";
			print GEN3 "$xmax3,$ymax3\n";
			print GEN3 "$xmax3,$ymin3\n";
			print GEN3 "$xmin3,$ymin3\n";
			print GEN3 "end\n";
			print CSV3 "$count3,$_,$mesh3,$m1,$m2,$m3\n";
			$count3++;
		}
	}
}
print GEN2 "end\n";

$count=1;
foreach $key (sort(keys(%mesh1))){
	$x1=substr($key,2,2);
	$y1=substr($key,0,2);
	$xmin=($x1+100);
	$ymin=($y1*40/60);
	$xmax=$xmin+1;
	$ymax=$ymin+(40/60);
	$xcen=$xmin+0.5;
	$ycen=$ymin+(20/60);
	print GEN1 "$count,$xcen,$ycen\n";
	print GEN1 "$xmin,$ymin\n";
	print GEN1 "$xmin,$ymax\n";
	print GEN1 "$xmax,$ymax\n";
	print GEN1 "$xmax,$ymin\n";
	print GEN1 "$xmin,$ymin\n";
	print GEN1 "end\n";
	print CSV1 "$count,$key\n";
	$count++;
}
print GEN1 "end\n";
